"""Offline secret scanning and public dependency metadata audits; never auto-fix, waive only as listed."""
import json
import secrets
import subprocess
import sys

from ci.bootstrap import install_tool
from ci.common import ROOT, environment, run, validate_runtime
from ci.report import write


def verify_secret_detection(scanner, private):
    canary = private / "canary"
    canary.mkdir(exist_ok=True)
    value = "ghp_" + secrets.token_hex(18)
    (canary / "credential.txt").write_text("token=" + value)
    output = private / "canary.json"
    with (private / "canary.log").open("w") as log:
        result = subprocess.run([scanner, "dir", str(canary), "--redact=100", "--no-banner",
                                 "--gitleaks-ignore-path=" + str(ROOT / ".gitleaksignore"),
                                 "--report-format=json", "--report-path=" + str(output)],
                                cwd=ROOT, env=environment(), stdout=log, stderr=subprocess.STDOUT, timeout=30)
    if result.returncode != 1 or not json.loads(output.read_text()) or value in output.read_text():
        raise ValueError("Secret canary detection/redaction failed")
    (canary / "credential.txt").unlink()


# Explicit, reviewed advisory waivers. Remove each one as soon as a fixed release exists.
# GHSA-fc5q-39xc-vjpf: picomatch <=4.0.7 extglob ReDoS. No patched release yet (4.0.7 is latest);
# reached only through lint tooling (typescript-eslint -> tinyglobby), never the app or container.
JAVASCRIPT_WAIVERS = ("GHSA-fc5q-39xc-vjpf",)


def javascript_audit(private):
    waivers = [f"--ignore={advisory}" for advisory in JAVASCRIPT_WAIVERS]
    run(["bun", "audit", "--json", *waivers], "javascript-advisories", private, env=environment())
    # Bun still lists ignored advisories in its JSON, so drop exactly the waived ones here.
    # Anything without a recognizable advisory URL counts as an unwaived finding.
    audit = json.loads((private / "javascript-advisories.log").read_text())
    if not isinstance(audit, dict):
        raise ValueError("Unrecognized JavaScript audit")
    waived = {f"https://github.com/advisories/{advisory}" for advisory in JAVASCRIPT_WAIVERS}
    remaining = {name: [a for a in found if not (isinstance(a, dict) and a.get("url") in waived)]
                 for name, found in audit.items()}
    if any(remaining.values()):
        raise ValueError("Unrecognized or vulnerable JavaScript audit")


def main():
    private = ROOT / "evidence/ci-private/security"
    private.mkdir(parents=True, exist_ok=True)
    try:
        validate_runtime()
        scanner = install_tool("gitleaks")
        verify_secret_detection(scanner, private)
        run([scanner, "git", "--redact=100", "--no-banner", "--log-opts=--all", "--report-format=json",
             "--report-path=" + str(private / "secrets.json")], "history-secrets", private, env=environment())
        if json.loads((private / "secrets.json").read_text()) != []:
            raise ValueError("Secret findings")
        run([sys.executable, "-m", "pip_audit", "--require-hashes", "--no-deps", "--disable-pip", "--strict",
             "-r", "requirements-ci.lock.txt", "-f", "json", "-o", str(private / "python.json")],
            "python-advisories", private, env=environment())
        audit = json.loads((private / "python.json").read_text())
        packages = audit["dependencies"]
        if not packages or any(p.get("skip_reason") or p.get("vulns") for p in packages):
            raise ValueError("Incomplete or vulnerable dependency inventory")
        javascript_audit(private)
        write("security", "passed", findings=0, packages=len(packages))
        return 0
    except (Exception, KeyboardInterrupt):
        write("security", "failed", failed=1)
        return 1


if __name__ == "__main__":
    sys.exit(main())
