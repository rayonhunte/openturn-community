"""Reject workflow drift from the owner-approved runner, cost and artifact policy."""
import re

import yaml

from ci.common import ROOT, TOOLCHAIN

GATE = "vars.OPENTURN_CI_ENABLED == 'true'"
CONDITIONS = {
    "validation": GATE + " && (github.event_name != 'pull_request' || "
                  "github.event.pull_request.head.repo.full_name == github.repository)",
    "integration": GATE + " && needs.validation.result == 'success'",
}
ARTIFACT_CONDITION = "${{ failure() && steps.reports.outcome == 'success' && !cancelled() }}"


def validate(workflow=None):
    if workflow is None:
        workflow = yaml.load((ROOT / ".github/workflows/ci.yml").read_text(), Loader=yaml.BaseLoader)
    if "secrets." in yaml.dump(workflow):
        raise ValueError("Repository/deployment secrets are not authorized")
    if set(workflow["on"]) != {"pull_request", "push", "workflow_dispatch"}:
        raise ValueError("Unexpected workflow trigger")
    if any(workflow["on"][event]["branches"] != ["dev", "main"] for event in ("push", "pull_request")):
        raise ValueError("Unexpected target branch")
    if workflow["permissions"] != {"contents": "read"}:
        raise ValueError("Workflow permissions exceed approval")
    if workflow["concurrency"] != {"group": "openturn-ci-${{ github.event.pull_request.number || github.ref }}",
                                   "cancel-in-progress": "true"}:
        raise ValueError("Superseded-run cancellation missing")
    if set(workflow["jobs"]) != {"validation", "integration"}:
        raise ValueError("Unexpected job or matrix")
    for name, job in workflow["jobs"].items():
        if job["if"] != CONDITIONS[name] or job["runs-on"] != "ubuntu-24.04":
            raise ValueError("Runner activation policy changed")
        if job["timeout-minutes"] != ("10" if name == "validation" else "20"):
            raise ValueError("Timeout policy changed")
        if set(job) - {"if", "runs-on", "timeout-minutes", "steps", "needs"}:
            raise ValueError("Unapproved job configuration")
        if name == "integration" and job["needs"] != "validation":
            raise ValueError("Sequential validation gate missing")
        seen = set()
        reports_verified = False
        for step in job["steps"]:
            if "run" in step and "${{" in step["run"]:
                raise ValueError("Context interpolation in shell")
            if step.get("run") == "python -m ci.report":
                reports_verified = step.get("id") == "reports"
            if "uses" not in step:
                continue
            repository, commit = step["uses"].split("@")
            if not re.fullmatch("[a-f0-9]{40}", commit) or commit != TOOLCHAIN["actions"][repository]["commit"]:
                raise ValueError("Unpinned action")
            seen.add(repository)
            inputs = step.get("with", {})
            if repository == "actions/checkout" and inputs.get("persist-credentials") != "false":
                raise ValueError("Persistent checkout credentials")
            if repository == "actions/setup-python" and inputs.get("python-version") != TOOLCHAIN["python"]:
                raise ValueError("Python version drift")
            if repository == "actions/setup-node" and (inputs.get("node-version") != TOOLCHAIN["node"]
                                                       or inputs.get("package-manager-cache") != "false"):
                raise ValueError("Node version/cache drift")
            if repository == "oven-sh/setup-bun" and (inputs.get("bun-version") != TOOLCHAIN["bun"]
                                                      or inputs.get("no-cache") != "true"):
                raise ValueError("Bun version drift")
            if repository == "actions/upload-artifact":
                if not reports_verified or step.get("if") != ARTIFACT_CONDITION:
                    raise ValueError("Unverified artifact upload")
                if inputs.get("path") != "evidence/ci-summary/*.json" or inputs.get("retention-days") != "7":
                    raise ValueError("Artifact path/retention changed")
                if inputs.get("include-hidden-files") != "false":
                    raise ValueError("Hidden artifact files permitted")
        if seen != set(TOOLCHAIN["actions"]):
            raise ValueError("Expected action missing")
    return True
