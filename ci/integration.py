"""Full regression run against newly owned loopback containers; no caller-supplied target."""
import argparse
import importlib.util
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import httpx
from alembic import command
from alembic.config import Config

from backend.pg_config import local_url
from ci.common import ROOT, TOOLCHAIN, CheckFailed, environment, run, stop, validate_runtime
from ci.databases import copy_database, drop_database
from ci.report import write

# Counts are explicit coverage gates, not silently reduced by filters/missing reports.
GROUPS = [
    ("demo", "demo", None, [("workflow-browser", "workflow-browser-results", 16), ("browser", "browser-results", 13)]),
    ("workflows", "secure", None, [("workflow-browser", "workflow-browser-results", 15)]),
    ("abuse", "secure", None, [("abuse-review-browser", "abuse-review-browser-results", 10),
                               ("abuse-browser", "abuse-browser-results", 5)]),
    ("guest-main", "secure", "Guest joins|Saved recovery|Desk claim|Changing customer|Lost command|Offline expiry|"
     "Logout in another|A private response|Customers of a", [("guest-browser", "guest-browser-results", 10)]),
    ("guest-review", "secure", "Review:|Retention:|Admin controls", [("guest-browser", "guest-browser-results", 11)]),
    ("staff", "secure", None, [("tenant-browser", "tenant-browser-results", 3), ("auth-browser", "browser-results", 7)]),
    ("privacy", "secure", None, [("auth-review-browser", "review-browser-results", 5),
                                 ("tenant-review-browser", "tenant-review-browser-results", 3)]),
    # The same staff sign-in checks with built-in accounts, so neither provider can drift from the other.
    ("accounts", "local", None, [("accounts-browser", "accounts-browser-results", 10),
                                 ("auth-browser", "browser-results", 7)]),
    ("accounts-privacy", "local", None, [("auth-review-browser", "review-browser-results", 5)]),
]
REQUIRED_MODULES = {"test_hosted", "test_container_cleanup", "test_container_review", "test_ci", "test_ci_review", "test_postgres", "test_postgres_transactions", "test_migrations", "test_auth", "test_auth_supabase",
                    "test_auth_review", "test_tenant_isolation", "test_tenant_review", "test_guests", "test_retention",
                    "test_abuse", "test_demo", "test_lifespan", "test_workflows", "test_workflow_api", "test_auth_provider",
                    "test_outbox", "test_outbox_delivery", "test_contacts", "test_resend", "test_resend_worker", "test_stop", "test_business_calendar",
                    "test_local_identity", "test_selfhost", "test_installer", "test_smtp", "test_team", "test_agents", "test_connect", "test_brand", "test_ticket_history", "test_text"}


# The sum of every group's expected scenarios above; tests/test_ci.py keeps the two in step.
BROWSER_TOTAL = 120


@contextmanager
def stage(label):
    """Print one fixed line per step so a local run shows where it is and where it stopped.
    Only static labels are printed: an exception's text can hold fixture credentials or SQL."""
    print(label + ": started", flush=True)
    try:
        yield
    except CheckFailed as error:
        reason = error.args[0] if error.args and isinstance(error.args[0], str) else "check"
        print(f"{label}: failed ({reason}; private diagnostics retained locally)", flush=True)
        raise
    except BaseException:
        print(label + ": failed (private diagnostics retained locally)", flush=True)
        raise
    print(label + ": passed", flush=True)


def pull_image(image, label, private, env, waits=(10, 30, 60)):
    """Download one pinned image.

    A registry sometimes refuses this machine for longer than a pause, so other registries that hold the image are
    asked in turn before each wait. The digest is the same in each, so Docker accepts only the same image."""
    sources = [image, *TOOLCHAIN["image_mirrors"].get(image, [])]
    for number, wait in enumerate((*waits, None)):
        for place, source in enumerate(sources):
            step = label + (f"-retry-{number}" if number else "") + (f"-mirror-{place}" if place else "")
            try:
                run(["docker", "pull", source], step, private, env=env)
                return
            except CheckFailed:
                if wait is None and source == sources[-1]:
                    raise
        time.sleep(wait)


def backend_run(args, label, private, **options):
    """Run one part of the backend tests and name the ones that fail.

    Only a test's module and function are printed. Its parameters, message and output can hold fixture
    credentials, so they stay in the private report.
    """
    try:
        run(args, label, private, **options)
    except CheckFailed:
        try:
            cases = list(ET.parse(Path(private) / (label + ".xml")).getroot().iter("testcase"))
        except (OSError, ET.ParseError):
            cases = []  # Stopped before it could write a report.
        failing = {"::".join(filter(None, (case.get("classname"), case.get("name", "").partition("[")[0])))
                   for case in cases if case.find("failure") is not None or case.find("error") is not None}
        for name in sorted(failing):
            if re.fullmatch(r"tests\.\w+(\.\w+)*(::\w+)?", name):
                print(f"{label}: failing test {name}", flush=True)
        raise


def backend_count(*paths):
    cases = [c for path in paths for c in ET.parse(path).getroot().iter("testcase")]
    if len(cases) < 482 or any(c.find(tag) is not None for c in cases for tag in ("skipped", "error", "failure")):
        raise CheckFailed("backend-coverage")
    modules = {p for c in cases for p in c.get("classname", "").split(".")}
    if not REQUIRED_MODULES <= modules:
        raise CheckFailed("backend-modules")
    return len(cases)


def container_step(private):
    """Name the part of the container check that failed. Only these fixed names are printed."""
    try:
        lines = (Path(private) / "container-validation.log").read_text(errors="replace").splitlines()
    except OSError:
        return
    for line in lines:
        found = re.match(r"(image-(?:web|operator|demo|proxy)|container-smoke|selfhost-smoke): failed", line)
        if found:
            print(f"container-validation: stopped in {found[1]}", flush=True)


def failure_details(private):
    """Say where each failed test stopped, the kind of error, and the database's own five-character code if it has
    one. These name code, never data. The message, SQL and test parameters stay in the private report."""
    found = set()
    for label in ("backend", "backend-serial"):
        try:
            cases = list(ET.parse(Path(private) / (label + ".xml")).getroot().iter("testcase"))
        except (OSError, ET.ParseError):
            continue  # Not run, or stopped before it could write a report.
        for case in cases:
            name = case.get("classname", "") + "::" + case.get("name", "").partition("[")[0]
            if not re.fullmatch(r"tests(\.\w+)+::\w+", name):
                continue
            for item in case.iterfind("properties/property"):
                kind, value = item.get("name"), item.get("value", "")
                if kind == "sqlstate" and re.fullmatch(r"[0-9A-Z]{5}", value):
                    found.add(f"{label}: database error {value} in {name}")
                if kind == "stopped" and re.fullmatch(r"(setup|call|teardown) \w+\.py:[0-9]+ \w+", value):
                    found.add(f"{label}: stopped in {value} in {name}")
    for line in sorted(found):
        print(line, flush=True)


def browser_count(path, expected):
    data = json.loads(Path(path).read_text())
    if data.get("failures") or data.get("errors") or not isinstance(data.get("passed"), list):
        raise CheckFailed("browser-results")
    if len(data["passed"]) != expected or len(set(data["passed"])) != expected:
        raise CheckFailed("browser-coverage")
    return expected


def fixture_directory(path):
    path = Path(path).resolve()
    if not path.is_relative_to((ROOT / "evidence").resolve()):
        raise ValueError("Fixture directory outside evidence")
    return path


def validate_docker():
    if os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT"):
        raise CheckFailed("docker-override")
    contexts = json.loads(subprocess.check_output(["docker", "context", "inspect"], env=environment(),
                                                  text=True, stderr=subprocess.DEVNULL, timeout=10))
    if len(contexts) != 1 or not contexts[0]["Endpoints"]["docker"]["Host"].startswith("unix:///"):
        raise CheckFailed("docker-nonlocal")


# Browser groups run in parallel, each with its own API port, database copy and state folder.
BROWSER_PORTS = tuple(range(4330, 4330 + len(GROUPS)))
BROWSER_PARALLEL = 4
# Longest groups first, so the slowest one never starts last.
BROWSER_ORDER = ("workflows", "abuse", "demo", "guest-review", "guest-main", "staff", "privacy", "accounts",
                 "accounts-privacy")
FIXTURE_PORTS = (4328, 4329, *BROWSER_PORTS, 55432, 55435, 55436)
# More workers than processors finish no sooner. They only slow each test, until its waits reach real time limits.
BACKEND_WORKERS = min(8, max(2, os.cpu_count() or 2))


def backend_commands(private):
    """Most tests run on parallel workers, each with its own database (tests/conftest.py). Tests that
    replay migrations read server-wide role memberships, so they run afterwards on their own."""
    common = [sys.executable, "-m", "pytest", "-q"]
    parallel = [*common, "-n", str(BACKEND_WORKERS), "--dist", "worksteal", "-m", "not server_roles",
                "--basetemp=" + str(private / "pytest"), "--junitxml=" + str(private / "backend.xml")]
    serial = [*common, "-m", "server_roles",
              "--basetemp=" + str(private / "pytest-serial"), "--junitxml=" + str(private / "backend-serial.xml")]
    return parallel, serial


def unused_ports():
    for port in FIXTURE_PORTS:
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                raise CheckFailed(f"port-{port}-in-use") from None  # A fixed port number, not the OS message.


def verify_stopped():
    # A closed listener may leave TIME_WAIT sockets, which must not be treated as a live service.
    for port in FIXTURE_PORTS:
        with socket.socket() as sock:
            sock.settimeout(.5)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                raise CheckFailed("listener-remains")


def services_module(private):
    spec = importlib.util.spec_from_file_location("owned_services", ROOT / "tests/auth_services.py")
    service = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(service)
    service.DIRECTORY = fixture_directory(private / "fixture")
    service.MANIFEST = service.DIRECTORY / "services.json"
    prefix = "openturn-ci-" + uuid4().hex[:12]
    service.PG, service.AUTH, service.MAIL = [prefix + "-" + name for name in ("postgres", "auth", "mail")]
    service.NETWORK = prefix
    service.IMAGES = list(TOOLCHAIN["images"].values())
    service.MIRRORS = TOOLCHAIN["image_mirrors"]  # The container check starts these services again by itself.
    return service


def wait_api(process, manifest, port, timeout=35):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if process.poll() is not None:
            raise CheckFailed("api-start")
        if manifest.exists():
            data = json.loads(manifest.read_text())
            if data["api"]["url"] != f"http://127.0.0.1:{port}":
                raise CheckFailed("api-origin")
            try:
                r = httpx.get(data["api"]["url"] + "/health", timeout=1, trust_env=False, follow_redirects=False)
                if r.status_code == 200 and r.headers.get("x-openturn-test-instance") == data["api"]["instance"]:
                    return data
            except httpx.HTTPError:
                pass
        time.sleep(.1)
    raise CheckFailed("api-readiness")


def browser_group(spec, port, private, service, env, register):
    """One group: its own database copy, API server on its own port, and evidence folder."""
    name, mode, selected, suites = spec
    print(f"browser-group {name}: started", flush=True)
    group = private / name
    group.mkdir()
    state = group / "state"
    manifest = state / "browser.json"
    register(None)  # Refuses to begin once another group has failed.
    database = copy_database(env["OPENTURN_TEST_POSTGRES_URL"], "browser_" + name.replace("-", "_"), private)
    count = 0
    try:
        with (group / "api.log").open("w") as log:
            process = subprocess.Popen([sys.executable, "tests/auth_browser_server.py", mode, "--guests",
                                        "--port", str(port), "--fixture-dir", str(service.DIRECTORY),
                                        "--state-dir", str(state), "--database", local_url(database).database],
                                       cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True)
            try:
                register(process)
                data = wait_api(process, manifest, port)
                browser_env = {**env, "OPENTURN_TEST_URL": data["api"]["url"],
                               "OPENTURN_TEST_AUTH_CREDENTIALS": str(manifest),
                               "OPENTURN_TEST_EVIDENCE_DIR": str(group)}
                if selected:
                    browser_env["OPENTURN_TEST_SCENARIO"] = selected
                for script, report, expected in suites:
                    run(["node", "tests/" + script + ".mjs"], name + "-" + script, group,
                        env=browser_env, timeout=180, on_start=register)
                    count += browser_count(group / (report + ".json"), expected)
            finally:
                register(process, remove=True)
                if stop(process) != 0:
                    raise CheckFailed("api-cleanup")
    finally:
        drop_database(database)
    return count


def browser_groups(private, service, env):
    """Run every group, BROWSER_PARALLEL at a time. The first failure stops all running servers and
    browsers, cancels groups not yet started, and is raised once everything has stopped. After that,
    any group still starting a server or browser has it stopped at once and stops itself."""
    running, lock, aborted = set(), threading.Lock(), threading.Event()

    def register(process, remove=False):
        """Track a started process; register(None) only checks. Refused once a group has failed."""
        with lock:
            if remove:
                running.discard(process)
                return
            if not aborted.is_set():
                if process is not None:
                    running.add(process)
                return
        if process is not None:
            try:
                stop(process)
            except Exception:
                pass
        raise CheckFailed("browser-aborted")

    order = sorted(range(len(GROUPS)), key=lambda i: BROWSER_ORDER.index(GROUPS[i][0]))
    total = 0
    with ThreadPoolExecutor(max_workers=BROWSER_PARALLEL) as pool:
        futures = []
        try:
            futures = [pool.submit(browser_group, GROUPS[i], BROWSER_PORTS[i], private, service, env, register)
                       for i in order]
            for future in as_completed(futures):
                total += future.result()
        except BaseException:
            with lock:
                aborted.set()  # Before the snapshot: any later registration is refused and stopped.
                started = list(running)
            for future in futures:
                future.cancel()
            for process in started:
                try:
                    stop(process)
                except Exception:
                    pass
            raise
    return total, len(GROUPS)


def interrupted(_signum, _frame):
    raise InterruptedError("Owned CI run interrupted")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pull", action="store_true", help="Fetch the three digest-pinned disposable images.")
    parser.add_argument("--quick", action="store_true",
                        help="Iteration only: skip the container image check. Never a release or CI result.")
    args = parser.parse_args()
    if args.quick and args.pull:
        parser.error("--quick never pulls images; use validate:pull for a full run.")
    private = ROOT / "evidence/ci-private" / ("integration-" + uuid4().hex)
    private.mkdir(parents=True, mode=0o700)
    service = services_module(private)
    env = environment()
    env["PYTHONPATH"] = str(ROOT)
    backend = browser = groups = 0
    status = "failed"
    # Signal handling is confined to this CLI, not application processes.
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    for sig in previous:
        signal.signal(sig, interrupted)
    try:
        with stage("toolchain-versions"):
            validate_runtime()
        with stage("docker-local"):
            validate_docker()
        with stage("ports-free"):
            unused_ports()  # Before creating anything; an occupied local listener is never replaced.
        if args.pull:
            for i, image in enumerate(service.IMAGES):
                pull_image(image, "image-" + str(i), private, env)
        with stage("fixture-services"):
            service.start()
        with stage("migrations"):
            fixture = json.loads(service.MANIFEST.read_text())
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes["url"] = fixture["postgres_url"]
            command.upgrade(config, "head")
        env.update(OPENTURN_TEST_POSTGRES_URL=fixture["postgres_url"],
                   OPENTURN_TEST_AUTH_MANIFEST=str(service.MANIFEST))
        print("backend: started (the full test suite takes several minutes)", flush=True)
        parallel, serial = backend_commands(private)
        backend_run(parallel, "backend", private, env=env, timeout=600)
        backend_run(serial, "backend-serial", private, env=env, timeout=300)
        with stage("backend-coverage"):
            backend = backend_count(private / "backend.xml", private / "backend-serial.xml")
        run(["bun", "build", "./web/main.tsx", "--outdir", str(service.DIRECTORY / "dist"),
             "--target", "browser", "--minify"], "frontend-build", private, env=env)
        browser, groups = browser_groups(private, service, env)
        with stage("browser-total"):
            if browser != BROWSER_TOTAL:
                raise CheckFailed("browser-total")
        with stage("fixture-teardown"):
            service.stop()
            verify_stopped()
        if args.quick:
            print("container-validation: skipped (quick run; not a release check)", flush=True)
        else:
            print("container-validation: started (image builds take several minutes)", flush=True)
            try:
                run([sys.executable, '-m', 'ci.container'], 'container-validation', private, env=env, timeout=1500,
                    stop_timeout=70)
            except CheckFailed:
                container_step(private)
                raise
        status = "passed"
    except (Exception, KeyboardInterrupt):
        # Exceptions, SQL and assertion bodies can contain ephemeral authentication material.
        # Only fixed aggregate fields are emitted/uploaded; private files are never artifact paths.
        status = "failed"
        failure_details(private)
    finally:
        for sig in previous:
            signal.signal(sig, signal.SIG_IGN)
        try:
            if service.MANIFEST.exists():
                validate_docker()
                service.stop()  # Exact recorded IDs and ownership labels, including partial startup.
            verify_stopped()
        except (Exception, KeyboardInterrupt):
            status = "failed"
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        # A quick run is recorded under its own name so it can never stand in for a full integration pass.
        write("integration-quick" if args.quick else "integration", status, backend=backend, browser=browser,
              groups=groups)
    return 0 if status == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
