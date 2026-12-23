"""Retry teardown of recorded CI fixtures, never discover/delete unrelated containers."""
import sys

from ci.common import ROOT
from ci.integration import services_module, validate_docker


def main():
    base = ROOT / "evidence/ci-private"
    try:
        validate_docker()
        if base.is_symlink():
            raise ValueError("Private directory symlink refused")
        from tests.container_smoke import remove_owned_api
        image_base = ROOT/'evidence/issue10-container'
        if image_base.is_symlink():
            raise ValueError('Image fixture directory symlink refused')
        failed = False
        for intent in sorted(image_base.glob('smoke-*/container-intent.json')):
            try:
                remove_owned_api(intent.parent)
            except Exception:
                failed = True
        from tests.selfhost_smoke import remove_owned_stack
        stack_base = ROOT/'evidence/selfhost'
        if stack_base.is_symlink():
            raise ValueError('Self-hosted fixture directory symlink refused')
        for record in sorted(stack_base.glob('smoke-*/project')):
            try:
                remove_owned_stack(record.parent)
            except Exception:
                failed = True
        targets = [(path, image_base) for path in sorted(image_base.glob('smoke-*/fixture/services.json'))]
        targets += [(path, base) for path in sorted(base.glob('integration-*/fixture/services.json'))]
        for manifest, allowed in targets:
            try:
                if manifest.is_symlink() or not manifest.resolve().is_relative_to(allowed.resolve()):
                    raise ValueError('Invalid cleanup manifest')
                services_module(manifest.parent.parent).stop()
            except Exception:
                failed = True
        if failed:
            print('Some recorded cleanup failed; remaining verified targets were still processed.', flush=True)
            return 1
        print("Recorded CI fixture cleanup complete.", flush=True)
        return 0
    except Exception:
        print("Recorded CI fixture cleanup failed; unverified resources were not removed.", flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
