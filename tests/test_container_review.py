"""Cancellation and independent cleanup regression proofs; no real Docker mutation."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

pytest.importorskip('alembic')
pytest.importorskip('jwt')

from ci import cleanup  # noqa: E402
from tests import container_smoke  # noqa: E402


@pytest.mark.skipif(sys.platform != 'linux', reason='Linux process-group lifecycle proof')
@pytest.mark.parametrize('stage', ['image-web', 'container-smoke'])
@pytest.mark.parametrize('ignore_term', [False, True])
def test_container_coordinator_termination_reaps_detached_worker(tmp_path, stage, ignore_term):
    marker = tmp_path/'worker.pid'
    worker = ('from pathlib import Path; import os,time,signal; '
              + ('signal.signal(signal.SIGTERM, signal.SIG_IGN); ' if ignore_term else '')
              + f'Path({str(marker)!r}).write_text(str(os.getpid())); time.sleep(60)')
    script = f'''
from pathlib import Path
import sys
from ci import common, container
container.ROOT = Path({str(tmp_path)!r})
container.validate_docker = lambda: None
container.subprocess.run = lambda *a, **kw: None
container.subprocess.check_output = lambda *a, **kw: 'sha256:'+'a'*64
def run(args, label, directory, **kwargs):
    if label == {stage!r}:
        assert 0 < kwargs['stop_timeout'] < 15
        common.run([sys.executable, '-c', {worker!r}], label, directory, timeout=50, stop_timeout=1)
container.run = run
try:
    container.main()
except BaseException:
    sys.exit(1)
'''
    parent = subprocess.Popen([sys.executable, '-c', script], cwd=Path(__file__).resolve().parents[1],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    worker_pid = None

    def alive(pid):
        path = Path(f'/proc/{pid}/stat')
        return path.exists() and path.read_text().split()[2] != 'Z'
    try:
        until = time.monotonic()+5
        while not marker.exists() and time.monotonic() < until:
            assert parent.poll() is None
            time.sleep(.02)
        assert marker.exists()
        worker_pid = int(marker.read_text())
        parent.send_signal(signal.SIGTERM)
        parent.wait(timeout=6)
        until = time.monotonic()+2
        while alive(worker_pid) and time.monotonic() < until:
            time.sleep(.02)
        assert not alive(worker_pid), 'A detached image-test worker survived coordinator cancellation.'
    finally:
        for pid in [parent.pid, worker_pid]:
            if pid is not None:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        parent.wait(timeout=5)


@pytest.mark.parametrize('failure', ['api-inspection', 'image-fixture', 'main-fixture'])
def test_retry_cleanup_continues_after_one_failed_owned_target(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(cleanup, 'ROOT', tmp_path)
    monkeypatch.setattr(cleanup, 'validate_docker', lambda: None)
    image = tmp_path/'evidence/issue10-container/smoke-a'
    main = tmp_path/'evidence/ci-private/integration-a'
    later = tmp_path/'evidence/ci-private/integration-b'
    for directory in (image, main, later):
        (directory/'fixture').mkdir(parents=True)
        (directory/'fixture/services.json').write_text('{}')
    (image/'container-intent.json').write_text('{}')
    remove = Mock(side_effect=RuntimeError('Cannot verify this API') if failure == 'api-inspection' else None)
    monkeypatch.setattr(container_smoke, 'remove_owned_api', remove)
    workers = {d: Mock() for d in (image, main, later)}
    if failure == 'image-fixture':
        workers[image].stop.side_effect = RuntimeError('This fixture is unavailable')
    elif failure == 'main-fixture':
        workers[main].stop.side_effect = RuntimeError('This fixture is unavailable')
    monkeypatch.setattr(cleanup, 'services_module', lambda directory: workers[directory])
    assert cleanup.main() == 1
    for worker in workers.values():
        worker.stop.assert_called_once()
