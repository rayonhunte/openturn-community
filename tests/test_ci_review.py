"""PR #26 regressions for interrupted creation, cleanup boundaries and process descendants."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("alembic")
pytest.importorskip("jwt")
from ci import cleanup, common, integration  # noqa: E402


class Socket:
    def __enter__(self):
        return self
    def __exit__(self, *_):
        pass
    def setsockopt(self, *_):
        pass
    def bind(self, _):
        pass


def service_at(tmp_path, monkeypatch):
    service = integration.services_module(common.ROOT / "evidence/ci-private/review-unit")
    monkeypatch.setattr(service, "DIRECTORY", tmp_path)
    monkeypatch.setattr(service, "MANIFEST", tmp_path / "services.json")
    return service


@pytest.mark.parametrize("lost", ["network", "container", "checkpoint"])
def test_creation_acknowledgement_loss_cleans_only_objects_owned_by_this_attempt(tmp_path, monkeypatch, lost):
    service = service_at(tmp_path, monkeypatch)
    monkeypatch.setattr(service.socket, "socket", Socket)
    monkeypatch.setattr(service.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1))
    if lost == "checkpoint":
        replace = service.os.replace
        writes = 0
        def interrupted_write(source, destination):
            nonlocal writes
            writes += 1
            if writes == 3:
                Path(source).write_text("{")
                raise RuntimeError("Checkpoint write interrupted after container creation")
            return replace(source, destination)
        monkeypatch.setattr(service.os, "replace", interrupted_write)
    objects = {}
    removed = []
    def labels(args):
        return dict(args[i+1].split("=", 1) for i, value in enumerate(args) if value == "--label")
    def docker(*args, **_):
        if args[:2] == ("image", "inspect"):
            return json.dumps([{"Id": "image"}])
        if args[:2] == ("network", "create"):
            objects["a"*64] = {"Id": "a"*64, "Name": service.NETWORK, "Labels": labels(args)}
            if lost == "network":
                raise RuntimeError("Lost network creation acknowledgement")
            return "a"*64
        if args[0] == "run":
            objects["b"*64] = {"Id": "b"*64, "Name": "/"+service.PG, "Config": {"Labels": labels(args)}}
            if lost == "checkpoint":
                return "b"*64
            raise RuntimeError("Lost container creation acknowledgement")
        if args[0] == "ps" or args[:2] == ("network", "ls"):
            result = []
            for identity, item in objects.items():
                if (args[0] == "ps") != ("Config" in item):
                    continue
                selected = True
                for i, arg in enumerate(args):
                    if arg != "--filter":
                        continue
                    key, value = args[i+1].split("=", 1)
                    if key == "id":
                        selected &= identity == value
                    elif key == "label":
                        label, expected = value.split("=", 1)
                        selected &= item.get("Config", item).get("Labels", {}).get(label) == expected
                if selected:
                    result.append(identity)
            return "\n".join(result)
        if args[0] == "inspect" or args[:2] == ("network", "inspect"):
            return json.dumps([objects[args[-1]]])
        if args[0] == "rm":
            assert "-v" in args, "Owned anonymous fixture volumes must be removed too"
            removed.append(args[-1])
            del objects[args[-1]]
            return ""
        if args[:2] == ("network", "rm"):
            if any("Config" in value and value["Config"]["Labels"].get("openturn.disposable.owner")
                   == objects[args[-1]]["Labels"].get("openturn.disposable.owner") for value in objects.values()):
                raise RuntimeError("Network still has an unrecorded container")
            removed.append(args[-1])
            del objects[args[-1]]
            return ""
        raise AssertionError("Unexpected Docker operation")
    monkeypatch.setattr(service, "docker", docker)
    with pytest.raises(RuntimeError):
        service.start()
    manifest = json.loads(service.MANIFEST.read_text())
    assert service.MANIFEST.stat().st_mode & 0o777 == 0o600
    # An unrelated disposable object must never be discovered by a broad name/label cleanup.
    objects["c"*64] = {"Id": "c"*64, "Name": "/foreign-disposable", "Config": {"Labels": {
        "openturn.issue3.disposable": "true", "openturn.disposable.owner": "foreign"}}}
    service.stop()
    assert set(objects) == {"c"*64}
    assert set(removed) == ({"a"*64} if lost == "network" else {"a"*64, "b"*64})
    assert manifest.get("owner") and not service.MANIFEST.exists()


def test_docker_timeout_is_bounded_and_does_not_echo_command_credentials(tmp_path, monkeypatch):
    service = service_at(tmp_path, monkeypatch)
    def hung(args, **kwargs):
        assert 0 < kwargs.get("timeout", 0) <= 15
        raise subprocess.TimeoutExpired(args, kwargs["timeout"], output="synthetic-private-value")
    monkeypatch.setattr(service.subprocess, "run", hung)
    with pytest.raises(RuntimeError) as error:
        service.docker("exec", "owned", "secret=synthetic-private-value")
    assert "synthetic-private-value" not in str(error.value)


def test_retry_cleanup_rejects_remote_docker_before_reading_owned_objects(tmp_path, monkeypatch):
    manifest = tmp_path / "evidence/ci-private/integration-test/fixture/services.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("{}")
    service = SimpleNamespace(stop=Mock())
    monkeypatch.setattr(cleanup, "ROOT", tmp_path)
    monkeypatch.setattr(cleanup, "services_module", lambda _: service)
    monkeypatch.setenv("DOCKER_HOST", "tcp://remote.invalid:2376")
    assert cleanup.main() == 1
    service.stop.assert_not_called()
    assert manifest.exists()


def test_successful_parent_exit_cannot_leave_its_owned_descendant_running(tmp_path):
    pid_file = tmp_path / "descendant.json"
    child = "import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(60)"
    code = ("import os,subprocess,sys,json;from pathlib import Path;"
            "p=subprocess.Popen([sys.executable,'-c',"+repr(child)+"]);"
            "Path("+repr(str(pid_file))+").write_text(json.dumps([os.getpid(),p.pid]))")
    def running(pid):
        p = Path('/proc') / str(pid) / 'stat'
        try:
            return p.read_text().rsplit(')',1)[1].split()[0] != 'Z'
        except (FileNotFoundError, ProcessLookupError):  # It can end between any check and the read.
            return False
    try:
        common.run([sys.executable, "-c", code], "owned-parent", tmp_path)
        _, pid = json.loads(pid_file.read_text())
        until = time.monotonic()+1
        while running(pid) and time.monotonic() < until:
            time.sleep(.02)
        assert not running(pid), "The parent exited but an owned child still runs"
    finally:
        if pid_file.exists():
            pgid, _ = json.loads(pid_file.read_text())
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_recorded_id_cannot_authorize_removing_another_attempts_container(tmp_path, monkeypatch):
    service = service_at(tmp_path, monkeypatch)
    identity, owner = "d"*64, "1"*32
    service.MANIFEST.write_text(json.dumps({"owner": owner, "planned": {
        "containers": ["owned-postgres", "owned-auth", "owned-mail"], "network": "owned-network"},
        "containers": [identity], "network": None}))
    calls = []
    def docker(*args):
        calls.append(args)
        if args[0] == "ps":
            return identity if "id="+identity in args else ""
        if args[:2] == ("network", "ls"):
            return ""
        if args[0] == "inspect":
            return json.dumps([{"Id": identity, "Name": "/owned-postgres", "Config": {"Labels": {
                "openturn.issue3.disposable": "true", "openturn.disposable.owner": "2"*32}}}])
        raise AssertionError("Deletion is not authorized")
    monkeypatch.setattr(service, "docker", docker)
    with pytest.raises(RuntimeError, match="unverified"):
        service.stop()
    assert not any(args[0] == "rm" for args in calls)
    assert service.MANIFEST.exists()
