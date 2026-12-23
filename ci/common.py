"""Bounded subprocesses with private diagnostics and static console messages."""
import json
import os
import platform
import signal
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLCHAIN = json.loads((ROOT / "ci/toolchain.json").read_text())


class CheckFailed(Exception):
    pass


def environment():
    return {k: v for k, v in os.environ.items() if not k.startswith("OPENTURN_")
            and k not in {"PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONPATH", "PYTHONHOME", "CHROME_PATH", "NODE_OPTIONS"}}


def run(args, label, directory, *, env=None, timeout=180, stop_timeout=15, on_start=None):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / (label + ".log")).open("w") as log:
        process = subprocess.Popen(args, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                   start_new_session=True)
        try:
            if on_start:
                on_start(process)  # Lets a parallel coordinator stop this process if another task fails.
            code = process.wait(timeout=timeout)
        except BaseException:
            stop(process, timeout=stop_timeout)
            raise
        stop(process, timeout=stop_timeout)
    print(label + (": passed" if code == 0 else ": failed (private diagnostics retained locally)"), flush=True)
    if code:
        raise CheckFailed(label)


def stop(process, timeout=15):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return process.wait()
    try:
        code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=5)
        raise CheckFailed("process-cleanup") from None
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    return code


def validate_runtime():
    if platform.python_version() != TOOLCHAIN["python"]:
        raise CheckFailed("python-version")
    for name in ("node", "bun"):
        value = subprocess.check_output([name, "--version"], text=True, stderr=subprocess.DEVNULL, env=environment(), timeout=10).strip().removeprefix("v")
        if value != TOOLCHAIN[name]:
            raise CheckFailed("tool-version")
