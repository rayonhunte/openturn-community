"""Frontend/static checks with a sanitized summary; no service startup."""
import sys

from ci.bootstrap import install_tool
from ci.common import ROOT, environment, run, validate_runtime
from ci.policy import validate
from ci.report import write


def main():
    private = ROOT / "evidence/ci-private/validation"
    commands = [
        (["bun", "run", "check"], "typescript"),
        (["bun", "run", "lint"], "eslint"),
        (["node", "node_modules/eslint/bin/eslint.js", "tests/**/*.mjs", "--config", "ci/eslint.config.mjs"], "browser-lint"),
        ([sys.executable, "-m", "ruff", "check", "backend", "tests", "ci"], "ruff"),
        (["bun", "test", "./tests/network.test.ts", "./tests/browser-target.test.mjs",
          "./tests/browser-fixture.test.mjs", "./tests/qr.test.ts", "./tests/text.test.ts"], "client-guards"),
        ([sys.executable, "-m", "pytest", "-q", "tests/test_ci.py", "tests/test_ci_review.py",
          "tests/test_container_cleanup.py", "tests/test_container_review.py", "--basetemp=" + str(private / "pytest")],
         "ci-guards"),
        (["bun", "build", "./web/main.tsx", "--outdir", str(private / "dist"), "--target", "browser", "--minify"],
         "frontend-build"),
    ]
    count = 0
    try:
        validate_runtime()
        validate()
        run([install_tool("actionlint"), "-color=false"], "workflow-syntax", private, env=environment())
        count += 1
        for args, label in commands:
            run(args, label, private, env=environment())
            count += 1
        write("validation", "passed", passed=count, failed=0)
        return 0
    except (Exception, KeyboardInterrupt):
        write("validation", "failed", passed=count, failed=1)
        return 1


if __name__ == "__main__":
    sys.exit(main())
