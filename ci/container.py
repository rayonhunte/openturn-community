"""Build pinned images and run owned local smoke checks, within the existing gated CI job."""
import signal
import subprocess
import sys
from uuid import uuid4

from ci.common import ROOT, environment, run
from ci.integration import validate_docker


def main():
    validate_docker()
    private = ROOT/'evidence/ci-private'/('container-'+uuid4().hex)
    private.mkdir(parents=True, mode=0o700)
    tags = []
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}

    def interrupted(_signum, _frame):
        # Unwind run() so it terminates/reaps its separately grouped child before outer teardown.
        for sig in previous:
            signal.signal(sig, signal.SIG_IGN)
        raise InterruptedError('Container coordinator interrupted.')
    for sig in previous:
        signal.signal(sig, interrupted)
    try:
        # 'demo' is built to prove the closed-preview target stays buildable; the smoke run uses web/operator.
        for target in ('web', 'operator', 'demo', 'proxy'):
            tag = 'openturn-ci-container-'+uuid4().hex+':'+target
            tags.append(tag)
            run(['docker', 'build', '--target', target, '-t', tag, '.'], 'image-'+target,
                private, env=environment(), timeout=240, stop_timeout=8)
        images = [subprocess.check_output(['docker', 'image', 'inspect', tag, '--format', '{{.Id}}'],
                  text=True, stderr=subprocess.DEVNULL, timeout=10).strip() for tag in tags]
        run([sys.executable, '-m', 'tests.container_smoke', '--image', images[0], '--operator-image', images[1]], 'container-smoke',
            private, env=environment(), timeout=180, stop_timeout=8)
        run([sys.executable, '-m', 'tests.selfhost_smoke', '--web-image', images[0], '--operator-image', images[1],
             '--proxy-image', images[3]], 'selfhost-smoke', private, env=environment(), timeout=900, stop_timeout=60)
        return 0
    finally:
        try:
            validate_docker()
            for tag in tags:
                # Remove only this invocation's tag; never prune shared images or caches.
                subprocess.run(['docker', 'image', 'rm', tag], capture_output=True, timeout=5)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (Exception, KeyboardInterrupt):
        print('Container validation failed; private diagnostics retained locally.', flush=True)
        raise SystemExit(1) from None
