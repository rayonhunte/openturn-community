"""Cost, target, coverage and artifact regression gates; no real Docker/service mutation."""
import copy
import json
import os
import signal
import socket
import subprocess
import sys
import xml.etree.ElementTree as ET
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

yaml = pytest.importorskip("yaml")
pytest.importorskip("alembic")
pytest.importorskip("jwt")

from ci import integration, policy, report  # noqa: E402
from ci.common import ROOT, CheckFailed, environment  # noqa: E402


@pytest.mark.parametrize("counts", [{"passed": "private-token"}, {"passed": True}, {"url": 1},
                                    {"failed": -1}, {"failed": 1_000_001}])
def test_artifact_summary_rejects_arbitrary_text_and_invalid_counts(counts):
    with pytest.raises(ValueError):
        report.summary("integration", "failed", **counts)


def test_summary_drops_no_unknown_fields_or_error_bodies(tmp_path):
    payload = report.summary("integration", "failed", backend=0, browser=0)
    (tmp_path / "integration.json").write_text(json.dumps({**payload, "error": "synthetic-private-material"}))
    with pytest.raises(ValueError):
        report.verify(tmp_path)


def test_sanitized_summary_and_job_output_never_copy_test_diagnostics(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(report, "SUMMARY", tmp_path)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    report.write("integration", "failed", backend=482, browser=0)
    assert report.verify(tmp_path)
    assert json.loads(capsys.readouterr().out) == {"stage": "integration", "status": "failed", "backend": 482, "browser": 0}
    assert set(tmp_path.iterdir()) == {tmp_path / "integration.json"}


def test_artifact_guard_rejects_empty_oversize_and_symlink_paths(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        report.verify(tmp_path)
    p = tmp_path / "integration.json"
    p.write_text(json.dumps(report.summary("integration", "passed", backend=482)))
    monkeypatch.setattr(report, "LIMIT", 4)
    with pytest.raises(ValueError):
        report.verify(tmp_path)
    monkeypatch.setattr(report, "LIMIT", 2*1024*1024)
    p.unlink()
    p.symlink_to(tmp_path.parent / "foreign")
    with pytest.raises(ValueError):
        report.verify(tmp_path)


def backend_xml(path):
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite")
    modules = sorted(integration.REQUIRED_MODULES)
    for i in range(482):
        ET.SubElement(suite, "testcase", classname=modules[i % len(modules)], name="case-" + str(i))
    ET.ElementTree(root).write(path)
    return root


@pytest.mark.parametrize("damage", ["skip", "failure", "error", "missing-module", "partial"])
def test_backend_gate_refuses_missing_or_skipped_required_coverage(tmp_path, damage):
    path = tmp_path / "backend.xml"
    root = backend_xml(path)
    cases = list(root.iter("testcase"))
    assert integration.backend_count(path) == 482
    if damage in {"skip", "failure", "error"}:
        ET.SubElement(cases[0], "skipped" if damage == "skip" else damage)
    elif damage == "missing-module":
        for case in cases:
            case.set("classname", "test_demo")
    else:
        root.find("testsuite").remove(cases[0])
    ET.ElementTree(root).write(path)
    with pytest.raises(CheckFailed):
        integration.backend_count(path)


def test_backend_gate_counts_the_parallel_and_serial_reports_together(tmp_path):
    parallel, serial = tmp_path / "backend.xml", tmp_path / "backend-serial.xml"
    backend_xml(parallel)
    root = ET.Element("testsuites")
    ET.SubElement(ET.SubElement(root, "testsuite"), "testcase", classname="tests.test_migrations", name="replay")
    ET.ElementTree(root).write(serial)
    assert integration.backend_count(parallel, serial) == 483
    ET.SubElement(root.find("testsuite/testcase"), "failure")
    ET.ElementTree(root).write(serial)
    with pytest.raises(CheckFailed):  # A failure in either report fails the gate.
        integration.backend_count(parallel, serial)


@pytest.mark.parametrize("payload", [{"passed": []}, {"passed": ["same", "same"]},
                                     {"passed": ["a", "b"], "errors": ["synthetic-private-material"]},
                                     {"passed": ["a", "b"], "failures": ["failure"]}])
def test_browser_gate_never_accepts_a_reduced_or_failed_group(tmp_path, payload):
    p = tmp_path / "browser.json"
    p.write_text(json.dumps(payload))
    with pytest.raises(CheckFailed):
        integration.browser_count(p, 2)


def test_inherited_targets_filters_and_node_preloads_cannot_redirect_the_run(monkeypatch):
    for key in ["OPENTURN_POSTGRES_URL", "OPENTURN_TEST_URL", "OPENTURN_TEST_SCENARIO", "PYTEST_ADDOPTS", "NODE_OPTIONS"]:
        monkeypatch.setenv(key, "foreign")
    assert not set(environment()) & {"OPENTURN_POSTGRES_URL", "OPENTURN_TEST_URL", "OPENTURN_TEST_SCENARIO",
                                     "PYTEST_ADDOPTS", "NODE_OPTIONS"}
    with pytest.raises(ValueError):
        integration.fixture_directory(ROOT / "data")
    monkeypatch.setenv("DOCKER_HOST", "tcp://remote.invalid:2376")
    with pytest.raises(CheckFailed):
        integration.validate_docker()
    monkeypatch.delenv("DOCKER_HOST")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    remote = [{"Endpoints": {"docker": {"Host": "ssh://remote.invalid"}}}]
    probe = Mock(return_value=json.dumps(remote))
    monkeypatch.setattr(integration.subprocess, "check_output", probe)
    with pytest.raises(CheckFailed):
        integration.validate_docker()
    probe.return_value = json.dumps([{"Endpoints": {"docker": {"Host": "unix:///var/run/docker.sock"}}}])
    integration.validate_docker()


def test_occupied_ports_fail_before_services_are_started_or_existing_resources_removed(tmp_path, monkeypatch):
    manifest = tmp_path / "absent.json"
    service = SimpleNamespace(MANIFEST=manifest, start=Mock(), stop=Mock())
    monkeypatch.setattr(integration, "ROOT", tmp_path)
    monkeypatch.setattr(integration, "validate_runtime", lambda: None)
    monkeypatch.setattr(integration, "validate_docker", lambda: None)
    monkeypatch.setattr(integration, "verify_stopped", lambda: None)
    monkeypatch.setattr(integration, "services_module", lambda _: service)
    monkeypatch.setattr(integration, "unused_ports", Mock(side_effect=OSError("occupied")))
    monkeypatch.setattr(integration, "write", Mock())
    monkeypatch.setattr(sys, "argv", ["integration"])
    handler = signal.getsignal(signal.SIGTERM)
    assert integration.main() == 1
    assert signal.getsignal(signal.SIGTERM) == handler
    service.start.assert_not_called()
    service.stop.assert_not_called()


def time_wait_port():
    """A free port whose only trace is a TIME_WAIT connection, as a just-stopped fixture service leaves."""
    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port)) as client:
            accepted, _ = server.accept()
            accepted.close()  # The listening side closes first, so the TIME_WAIT is on the service port.
            client.recv(1)
    return port


@pytest.mark.parametrize("live", [False, True])
def test_fixture_start_accepts_time_wait_ports_but_never_a_live_listener(tmp_path, monkeypatch, live):
    monkeypatch.setattr(integration, "fixture_directory", lambda path: path)  # The real module, in tmp_path.
    service = integration.services_module(tmp_path)
    port = time_wait_port()
    monkeypatch.setattr(service, "PORTS", (port,))
    monkeypatch.setattr(service.subprocess, "run", Mock(return_value=SimpleNamespace(returncode=1)))
    past_ports = Mock(side_effect=RuntimeError("past the port check"))
    monkeypatch.setattr(service, "docker", past_ports)
    with socket.socket() as listener:
        if live:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", port))
            listener.listen()
            with pytest.raises(OSError):
                service.start()
            past_ports.assert_not_called()
        else:
            with pytest.raises(RuntimeError, match="past the port check"):
                service.start()


def test_browser_total_matches_the_groups():
    expected = sum(count for _, _, _, suites in integration.GROUPS for _, _, count in suites)
    assert integration.BROWSER_TOTAL == expected, "update BROWSER_TOTAL when a group's expected count changes"


def test_progress_lines_name_the_step_that_failed_without_private_detail(tmp_path, monkeypatch, capsys):
    manifest = tmp_path / "absent.json"
    service = SimpleNamespace(MANIFEST=manifest, start=Mock(), stop=Mock())
    monkeypatch.setattr(integration, "ROOT", tmp_path)
    monkeypatch.setattr(integration, "validate_runtime", lambda: None)
    monkeypatch.setattr(integration, "validate_docker", Mock(side_effect=integration.CheckFailed("docker-nonlocal")))
    monkeypatch.setattr(integration, "verify_stopped", lambda: None)
    monkeypatch.setattr(integration, "services_module", lambda _: service)
    monkeypatch.setattr(integration, "write", Mock())
    monkeypatch.setattr(sys, "argv", ["integration"])
    assert integration.main() == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines == ["toolchain-versions: started", "toolchain-versions: passed", "docker-local: started",
                     "docker-local: failed (docker-nonlocal; private diagnostics retained locally)"]
    monkeypatch.setattr(integration, "validate_docker", lambda: None)
    monkeypatch.setattr(integration, "unused_ports", Mock(side_effect=OSError("secret-port-detail 55432")))
    assert integration.main() == 1
    output = capsys.readouterr().out
    assert "ports-free: failed (private diagnostics retained locally)" in output
    assert "secret-port-detail" not in output and "55432" not in output
    service.start.assert_not_called()


def test_a_failed_test_reports_its_name_and_database_error_code_and_nothing_else(tmp_path, capsys):
    """Runs the real tests/conftest.py, on two workers as the hosted run does."""
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "__init__.py").touch()
    (tests / "conftest.py").write_text((ROOT / "tests/conftest.py").read_text())
    (tests / "test_sample.py").write_text("""
import pytest

class Failure(Exception):
    def __init__(self, code):
        super().__init__("synthetic-private-message")
        self.orig = self if code is None else type("Driver", (), {"sqlstate": code})()

@pytest.mark.parametrize("value", ["synthetic-private-token"])
def test_full(value):
    raise Failure("53100")

@pytest.mark.parametrize("code", [None, "synthetic-private-code"])
def test_no_code(code):
    raise Failure(code)

def test_expected():
    with pytest.raises(Failure):
        raise Failure("53000")
""")
    with pytest.raises(CheckFailed, match="backend"):
        integration.backend_run([sys.executable, "-m", "pytest", "-q", "-n", "2", "-p", "no:cacheprovider",
                                 "--rootdir=" + str(tmp_path), "--basetemp=" + str(tmp_path / "temp"),
                                 "--junitxml=" + str(tmp_path / "backend.xml"), str(tests)],
                                "backend", tmp_path, env={**environment(), "PYTHONPATH": str(ROOT)}, timeout=60)
    assert "synthetic-private-message" in (tmp_path / "backend.xml").read_text()
    (tmp_path / "backend-serial.xml").write_text("<testsuites")  # A broken report hides nothing else.
    integration.failure_details(tmp_path)
    assert capsys.readouterr().out.splitlines() == [
        "backend: failed (private diagnostics retained locally)",
        "backend: failing test tests.test_sample::test_full",
        "backend: failing test tests.test_sample::test_no_code",
        "backend: database error 53100 in tests.test_sample::test_full",
        "backend: stopped in call test_sample.py:11 Failure in tests.test_sample::test_full",
        "backend: stopped in call test_sample.py:15 Failure in tests.test_sample::test_no_code"]


def test_partial_owned_startup_is_cleaned_and_reports_only_fixed_status(tmp_path, monkeypatch):
    manifest = tmp_path / "services.json"
    def start():
        manifest.write_text("{}")
        raise RuntimeError("synthetic-sensitive-startup-error")
    service = SimpleNamespace(MANIFEST=manifest, start=start, stop=Mock())
    output = Mock()
    monkeypatch.setattr(integration, "ROOT", tmp_path)
    monkeypatch.setattr(integration, "validate_runtime", lambda: None)
    monkeypatch.setattr(integration, "validate_docker", lambda: None)
    monkeypatch.setattr(integration, "verify_stopped", lambda: None)
    monkeypatch.setattr(integration, "services_module", lambda _: service)
    monkeypatch.setattr(integration, "unused_ports", lambda: None)
    monkeypatch.setattr(integration, "write", output)
    monkeypatch.setattr(sys, "argv", ["integration"])
    assert integration.main() == 1
    service.stop.assert_called_once()
    output.assert_called_once_with("integration", "failed", backend=0, browser=0, groups=0)


def test_cleanup_refuses_an_unverified_container_id(tmp_path, monkeypatch):
    service = integration.services_module(ROOT / "evidence/ci-private/unit-only")
    monkeypatch.setattr(service, "DIRECTORY", tmp_path)
    monkeypatch.setattr(service, "MANIFEST", tmp_path / "services.json")
    identity = "a"*64
    service.MANIFEST.write_text(json.dumps({"containers": [identity], "network": None}))
    docker = Mock(side_effect=[identity, json.dumps([{"Id": "b"*64, "Config": {"Labels": {"openturn.issue3.disposable": "true"}}}])])
    monkeypatch.setattr(service, "docker", docker)
    with pytest.raises(RuntimeError):
        service.stop()
    assert docker.call_args_list[-1].args == ("inspect", identity)
    assert all(c.args[0] != "rm" for c in docker.call_args_list)


def test_failed_backend_tests_are_named_without_their_values_or_messages(tmp_path, monkeypatch, capsys):
    """A hosted log has to say which test failed, and nothing a test held at the time."""
    def failing(args, label, *_, **__):
        root = ET.Element("testsuites")
        for classname, name, tag in [("tests.test_auth", "test_sign_in[synthetic-private-token]", "failure"),
                                     ("tests.test_auth", "test_sign_in[another]", "failure"),
                                     ("tests.test_demo.TestReset", "test_reset", "error"),
                                     ("", "tests.test_broken", "error"),
                                     ("synthetic private words", "not a test", "failure"),
                                     ("tests.test_auth", "test_fine", None)]:
            case = ET.SubElement(root, "testcase", classname=classname, name=name)
            if tag:
                ET.SubElement(case, tag, message="synthetic-private-message").text = "synthetic-private-body"
        ET.ElementTree(root).write(tmp_path / (label + ".xml"))
        raise CheckFailed(label)
    monkeypatch.setattr(integration, "run", failing)
    with pytest.raises(CheckFailed):
        integration.backend_run([], "backend", tmp_path)
    assert capsys.readouterr().out.splitlines() == [
        "backend: failing test tests.test_auth::test_sign_in",
        "backend: failing test tests.test_broken",
        "backend: failing test tests.test_demo.TestReset::test_reset"]


@pytest.mark.parametrize("content", [None, "<testsuites"])
def test_a_missing_or_broken_backend_report_still_reports_the_failed_run(tmp_path, monkeypatch, content):
    if content:
        (tmp_path / "backend.xml").write_text(content)
    monkeypatch.setattr(integration, "run", Mock(side_effect=CheckFailed("backend")))
    with pytest.raises(CheckFailed, match="backend"):
        integration.backend_run([], "backend", tmp_path)


@pytest.mark.parametrize("event", ["push", "pull_request"])
@pytest.mark.parametrize("branches", [["dev"], ["main"], ["dev", "main", "other"], ["**"]])
def test_workflow_policy_runs_on_dev_and_main_only(event, branches):
    """The private repository works in dev; the public one has only main."""
    workflow = yaml.load((ROOT / ".github/workflows/ci.yml").read_text(), Loader=yaml.BaseLoader)
    assert workflow["on"][event]["branches"] == ["dev", "main"]
    workflow["on"][event]["branches"] = branches
    with pytest.raises(ValueError, match="target branch"):
        policy.validate(workflow)


@pytest.mark.parametrize("damage", ["gate", "runner", "permissions", "trigger", "action", "artifact", "retention", "verification"])
def test_workflow_policy_rejects_paid_privileged_or_unverified_changes(damage):
    workflow = yaml.load((ROOT / ".github/workflows/ci.yml").read_text(), Loader=yaml.BaseLoader)
    assert policy.validate(copy.deepcopy(workflow))
    job = workflow["jobs"]["validation"]
    if damage == "gate":
        job["if"] = "true"
    elif damage == "runner":
        job["runs-on"] = "windows-latest"
    elif damage == "permissions":
        workflow["permissions"] = {"contents": "write"}
    elif damage == "trigger":
        workflow["on"]["pull_request_target"] = {}
    elif damage == "action":
        job["steps"][0]["uses"] = "actions/checkout@v7"
    else:
        upload = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@"))
        if damage == "artifact":
            upload["with"]["path"] = "evidence/**"
        elif damage == "retention":
            upload["with"]["retention-days"] = "90"
        else:
            upload["if"] = "always()"
    with pytest.raises(ValueError):
        policy.validate(workflow)


def test_repeated_cleanup_skips_already_removed_exact_ids_without_touching_foreign_objects(tmp_path, monkeypatch):
    service = integration.services_module(ROOT / "evidence/ci-private/unit-only")
    monkeypatch.setattr(service, "DIRECTORY", tmp_path)
    monkeypatch.setattr(service, "MANIFEST", tmp_path / "services.json")
    identity = "a"*64
    service.MANIFEST.write_text(json.dumps({"containers": [identity], "network": None}))
    docker = Mock(return_value="")
    monkeypatch.setattr(service, "docker", docker)
    service.stop()
    docker.assert_called_once_with("ps", "--all", "--quiet", "--no-trunc", "--filter", "id="+identity)
    assert not service.MANIFEST.exists()


def test_tool_cache_integrity_is_checked_before_execution(tmp_path, monkeypatch):
    from ci import bootstrap
    monkeypatch.setattr(bootstrap, "ROOT", tmp_path)
    spec = bootstrap.TOOLCHAIN["gitleaks"]
    directory = tmp_path / "tools/ci" / ("gitleaks-"+spec["version"])
    directory.mkdir(parents=True)
    (directory / "download.tar.gz").write_bytes(b"not-a-verified-tool")
    with pytest.raises(ValueError, match="integrity"):
        bootstrap.install_tool("gitleaks")
    assert not (directory / "gitleaks").exists()


def test_timeout_reaps_owned_subprocess_without_printing_its_private_output(tmp_path, capsys):
    from ci.common import run
    pid = tmp_path / "child.pid"
    code = "import os,time;from pathlib import Path;Path("+repr(str(pid))+ ").write_text(str(os.getpid()));print('synthetic-private-value',flush=True);time.sleep(60)"
    with pytest.raises(subprocess.TimeoutExpired):
        run([sys.executable, "-c", code], "owned-timeout", tmp_path, timeout=.5)
    assert "synthetic-private-value" not in capsys.readouterr().out
    assert "synthetic-private-value" in (tmp_path / "owned-timeout.log").read_text()
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)


def test_teardown_accepts_closed_time_wait_sockets_but_rejects_an_active_listener(monkeypatch):
    class Socket:
        live = False
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def settimeout(self, _):
            pass
        def bind(self, _):
            raise OSError("TIME_WAIT prevents a fresh non-reusable bind")
        def connect_ex(self, _):
            return 0 if self.live else 111
    monkeypatch.setattr(integration.socket, "socket", Socket)
    integration.verify_stopped()
    Socket.live = True
    with pytest.raises(CheckFailed, match="listener-remains"):
        integration.verify_stopped()


def test_an_occupied_fixture_port_is_named(monkeypatch):
    import socket

    from ci import integration
    # Hold an OS-chosen port: the real fixture ports are already in use while validation runs this suite.
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen()
        port = held.getsockname()[1]
        monkeypatch.setattr(integration, "FIXTURE_PORTS", (port,))
        with pytest.raises(integration.CheckFailed, match=f"^port-{port}-in-use$"):
            integration.unused_ports()


def _replays_migrations(node):
    """A live (not offline sql=True) alembic upgrade/downgrade call anywhere inside node."""
    import ast
    for call in ast.walk(node):
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr in {"upgrade", "downgrade"}
                and isinstance(call.func.value, ast.Name) and call.func.value.id == "command"
                and not any(k.arg == "sql" for k in call.keywords)):
            return True
    return False


def _marked(decorators):
    import ast
    return any("server_roles" in ast.unparse(d) for d in decorators)


def test_every_migration_replay_is_kept_off_parallel_workers():
    # Migration safety checks read server-wide role memberships, which other xdist workers change.
    import ast
    unmarked = []
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        tree = ast.parse(path.read_text())
        module_marked = any(isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "pytestmark" for t in n.targets)
                            and "server_roles" in ast.unparse(n.value) for n in tree.body)
        functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
        helpers = {f.name for f in functions if not f.name.startswith("test_") and _replays_migrations(f)}
        for f in functions:
            uses_database = "postgres_url" in {a.arg for a in f.args.args}
            if not f.name.startswith("test_") or not uses_database or module_marked or _marked(f.decorator_list):
                continue
            called = {n.func.id for n in ast.walk(f) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
            if _replays_migrations(f) or called & helpers:
                unmarked.append(f"{path.name}::{f.name}")
    assert unmarked == []


def test_parallel_backend_pass_excludes_and_serial_pass_selects_server_role_tests():
    parallel, serial = integration.backend_commands(ROOT / "evidence/x")
    def marker(command):  # The last -m is pytest's marker filter; the first is python -m pytest.
        return command[len(command) - 1 - command[::-1].index("-m") + 1]
    assert "-n" in parallel and marker(parallel) == "not server_roles"
    assert "-n" not in serial and marker(serial) == "server_roles"
    assert {a for a in parallel if a.startswith("--junitxml")} != {a for a in serial if a.startswith("--junitxml")}


def test_browser_groups_have_their_own_ports_and_run_longest_first():
    names = [g[0] for g in integration.GROUPS]
    assert sorted(integration.BROWSER_ORDER) == sorted(names)
    ports = integration.BROWSER_PORTS
    assert len(set(ports)) == len(names)
    assert not set(ports) & {4317, 4318, 4328, 4329, 55432, 55435, 55436}
    assert set(ports) <= set(integration.FIXTURE_PORTS)  # Checked free before the run and stopped after it.


class FakeProcess:  # Hashable like subprocess.Popen, which the coordinator keeps in a set.
    def __init__(self, pid):
        import threading
        self.pid, self.done = pid, threading.Event()


def test_parallel_browser_groups_never_share_a_port_state_folder_or_database(tmp_path, monkeypatch):
    launched, dropped = [], []
    monkeypatch.setattr(integration, "copy_database",
                        lambda url, suffix, lock: f"postgresql+psycopg://u:p@127.0.0.1:55432/openturn_disposable_x_{suffix}")
    monkeypatch.setattr(integration, "drop_database", dropped.append)
    monkeypatch.setattr(integration, "wait_api", lambda process, manifest, port: {"api": {"url": f"http://127.0.0.1:{port}"}})
    monkeypatch.setattr(integration, "run", lambda *a, **k: None)
    monkeypatch.setattr(integration, "browser_count", lambda path, expected: expected)
    monkeypatch.setattr(integration, "stop", lambda process: 0)

    def popen(args, **kwargs):
        launched.append(args)
        return FakeProcess(0)
    monkeypatch.setattr(integration.subprocess, "Popen", popen)
    service = SimpleNamespace(DIRECTORY=tmp_path / "fixture")
    env = {"OPENTURN_TEST_POSTGRES_URL": "postgresql+psycopg://u:p@127.0.0.1:55432/openturn_disposable_x"}
    total, groups = integration.browser_groups(tmp_path, service, env)
    assert (total, groups) == (integration.BROWSER_TOTAL, len(integration.GROUPS))

    def option(args, name):
        return args[args.index(name) + 1]
    for name in ("--port", "--state-dir", "--database"):
        assert len({option(a, name) for a in launched}) == len(integration.GROUPS), name
    assert len(dropped) == len(integration.GROUPS)  # Every copy is removed after its group.


def test_one_failing_browser_group_stops_the_others_and_is_reported(tmp_path, monkeypatch):
    import threading
    stopped, started = [], threading.Event()

    def group(spec, port, private, service, env, register):
        if spec[0] == "workflows":  # First in BROWSER_ORDER.
            started.wait(5)
            raise CheckFailed("workflows-workflow-browser")
        process = FakeProcess(port)
        register(process)
        started.set()
        process.done.wait(5)  # Runs until the coordinator stops it.
        return 0

    def stop(process):
        stopped.append(process.pid)
        process.done.set()
        return 0
    monkeypatch.setattr(integration, "browser_group", group)
    monkeypatch.setattr(integration, "stop", stop)
    with pytest.raises(CheckFailed, match="^workflows-workflow-browser$"):
        integration.browser_groups(tmp_path, SimpleNamespace(), {})
    assert stopped  # A still-running group was stopped rather than left to time out.


def test_only_validate_quick_skips_the_container_check(monkeypatch):
    scripts = json.loads((ROOT / "package.json").read_text())["scripts"]
    assert "--quick" in scripts["validate:quick"]
    for name in ("validate", "validate:pull"):
        assert "--quick" not in scripts[name] and scripts[name].endswith(
            "ci.integration" + (" --pull" if name == "validate:pull" else ""))
    source = (ROOT / "ci/integration.py").read_text()
    # The container check runs unless --quick is given, and a quick run reports under its own name.
    assert "if args.quick:" in source and "'ci.container'" in source
    assert '"integration-quick" if args.quick else "integration"' in source
    monkeypatch.setattr(sys, "argv", ["ci.integration", "--quick", "--pull"])
    with pytest.raises(SystemExit):  # Refused before any fixture is created.
        integration.main()


def test_a_group_starting_after_another_fails_is_stopped_at_once(tmp_path, monkeypatch):
    import threading
    import time
    failed, stopped = threading.Event(), []

    def group(spec, port, private, service, env, register):
        if spec[0] == "workflows":
            failed.set()
            raise CheckFailed("workflows-workflow-browser")
        failed.wait(5)
        time.sleep(.2)  # The coordinator has already stopped what was running.
        process = FakeProcess(port)
        try:
            register(process)  # A late start, e.g. the next suite's browser.
            process.done.wait(30)  # Would run to its own timeout if nothing stopped it.
        finally:
            register(process, remove=True)
        return 0

    def stop(process):
        stopped.append(process.pid)
        process.done.set()
        return 0
    monkeypatch.setattr(integration, "browser_group", group)
    monkeypatch.setattr(integration, "stop", stop)
    started = time.monotonic()
    with pytest.raises(CheckFailed, match="^workflows-workflow-browser$"):
        integration.browser_groups(tmp_path, SimpleNamespace(), {})
    assert time.monotonic() - started < 5
    assert stopped


def test_javascript_audit_waives_only_the_unfixed_picomatch_advisory(monkeypatch, tmp_path):
    from ci import security
    calls = []

    def fake_run(argv, label, private, env):
        calls.append(argv)
        (private / f"{label}.log").write_text("{}")

    monkeypatch.setattr(security, "run", fake_run)
    security.javascript_audit(tmp_path)
    waivers = [a for a in calls[0] if a.startswith("--ignore")]
    assert waivers == ["--ignore=GHSA-fc5q-39xc-vjpf"]


def test_javascript_audit_still_fails_on_unwaived_findings(monkeypatch, tmp_path):
    from ci import security

    def fake_run(argv, label, private, env):
        (private / f"{label}.log").write_text('{"other":[{"url":"https://github.com/advisories/GHSA-x"}]}')

    monkeypatch.setattr(security, "run", fake_run)
    with pytest.raises(ValueError):
        security.javascript_audit(tmp_path)


def test_javascript_audit_drops_only_waived_entries_from_bun_json(monkeypatch, tmp_path):
    # `bun audit --ignore` still lists ignored advisories in --json output; only the exit code changes.
    from ci import security
    waived = {"url": "https://github.com/advisories/GHSA-fc5q-39xc-vjpf"}
    other = {"url": "https://github.com/advisories/GHSA-aaaa-bbbb-cccc"}

    def audit(payload):
        def fake_run(argv, label, private, env):
            (private / f"{label}.log").write_text(json.dumps(payload))
        monkeypatch.setattr(security, "run", fake_run)
        security.javascript_audit(tmp_path)

    audit({"picomatch": [waived]})
    with pytest.raises(ValueError):
        audit({"picomatch": [waived, other]})
    with pytest.raises(ValueError):
        audit({"picomatch": [{"id": 1}]})


def test_an_image_download_is_tried_again_and_a_lasting_failure_still_stops_the_run(tmp_path, monkeypatch):
    tried, pauses, failures = [], [], 2

    def run(args, label, directory, *, env=None):
        tried.append((args[-1], label))
        if len(tried) <= failures:
            raise CheckFailed(label)

    monkeypatch.setattr(integration, "run", run)
    monkeypatch.setattr(integration.time, "sleep", pauses.append)
    integration.pull_image("pinned", "image-1", tmp_path, {})
    assert tried == [("pinned", "image-1"), ("pinned", "image-1-retry-1"), ("pinned", "image-1-retry-2")]
    assert pauses == [10, 30]
    tried.clear()
    failures = 99
    with pytest.raises(CheckFailed):
        integration.pull_image("pinned", "image-1", tmp_path, {})
    assert len(tried) == 4


def test_a_refused_image_comes_from_another_registry_under_the_same_digest(tmp_path, monkeypatch):
    mirrors = integration.TOOLCHAIN["image_mirrors"]
    pinned = integration.TOOLCHAIN["images"].values()
    for image, others in mirrors.items():
        assert image in pinned and others
        registries = {name.split("/")[0] if "." in name.split("/")[0] else "docker.io" for name in (image, *others)}
        assert len(registries) == len(others) + 1
        assert {name.partition("@")[2] for name in others} == {image.partition("@")[2]}
    image, others = next(iter(mirrors.items()))
    tried, pauses, refused = [], [], {image}

    def run(args, label, directory, *, env=None):
        tried.append((args[-1], label))
        if args[-1] in refused:
            raise CheckFailed(label)

    monkeypatch.setattr(integration, "run", run)
    monkeypatch.setattr(integration.time, "sleep", pauses.append)
    integration.pull_image(image, "image-1", tmp_path, {})
    assert tried == [(image, "image-1"), (others[0], "image-1-mirror-1")] and pauses == []
    refused.update(others)
    with pytest.raises(CheckFailed):
        integration.pull_image(image, "image-1", tmp_path, {})
    assert pauses == [10, 30, 60] and len(tried) == 2 + 4 * (1 + len(others))


def test_the_services_start_from_an_image_that_came_from_another_registry(tmp_path, monkeypatch):
    service = integration.services_module(ROOT / "evidence/ci-private/unit-only")
    image, others = next(iter(service.MIRRORS.items()))
    assert image in service.IMAGES
    held = {others[-1]}

    def docker(*args):
        if args[-1] not in held:
            raise RuntimeError("absent")
        return json.dumps([{"Id": "id of " + args[-1]}])

    monkeypatch.setattr(service, "docker", docker)
    assert service.image_id(image) == "id of " + others[-1]
    held.add(image)
    assert service.image_id(image) == "id of " + image
    held.clear()
    with pytest.raises(RuntimeError):
        service.image_id(image)


def test_a_failed_container_check_names_its_step_and_nothing_else(tmp_path, capsys):
    integration.container_step(tmp_path)
    (tmp_path / "container-validation.log").write_text(
        "image-web: passed\nselfhost-smoke: failed (secret)\npassword: failed\n")
    integration.container_step(tmp_path)
    assert capsys.readouterr().out == "container-validation: stopped in selfhost-smoke\n"
