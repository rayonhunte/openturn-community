"""Allowlisted aggregate reports. Never copy arbitrary test output into CI artifacts."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUMMARY = ROOT / "evidence/ci-summary"
STAGES = {"validation", "security", "integration", "integration-quick"}
METRICS = {"passed", "failed", "skipped", "backend", "browser", "groups", "findings", "packages"}
LIMIT = 2 * 1024 * 1024


def summary(stage, status, **counts):
    if stage not in STAGES or status not in {"passed", "failed"}:
        raise ValueError("Invalid summary category")
    if set(counts) - METRICS or any(type(v) is not int or not 0 <= v <= 1_000_000 for v in counts.values()):
        raise ValueError("Invalid summary counts")
    return {"stage": stage, "status": status, **counts}


def write(stage, status, **counts):
    data = summary(stage, status, **counts)
    SUMMARY.mkdir(parents=True, exist_ok=True)
    target = SUMMARY / (stage + ".json")
    if target.is_symlink():
        raise ValueError("Summary symlink refused")
    target.write_text(json.dumps(data, sort_keys=True) + "\n")
    if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_STEP_SUMMARY"):
        job_summary = Path(os.environ["GITHUB_STEP_SUMMARY"])
        if job_summary.is_symlink() or not job_summary.resolve().is_relative_to(Path(os.environ["RUNNER_TEMP"]).resolve()):
            raise ValueError("Unexpected job summary path")
        with job_summary.open("a") as stream:
            stream.write("\n" + stage + ": " + status + "\n\n")
            for key, value in counts.items():
                stream.write("- " + key + ": " + str(value) + "\n")
    print(json.dumps(data, sort_keys=True), flush=True)
    return data


def verify(directory=SUMMARY):
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Summary directory required")
    size = 0
    paths = list(directory.iterdir())
    if not paths:
        raise ValueError("No summaries present")
    for path in paths:
        if path.is_symlink() or path.name not in {s + ".json" for s in STAGES} or not path.is_file():
            raise ValueError("Artifact path not allowlisted")
        size += path.stat().st_size
        if size > LIMIT:
            raise ValueError("Artifact size limit exceeded")
        data = json.loads(path.read_text())
        if set(data) - ({"stage", "status"} | METRICS):
            raise ValueError("Unexpected summary field")
        clean = summary(data["stage"], data["status"], **{k: v for k, v in data.items() if k in METRICS})
        if clean["stage"] + ".json" != path.name:
            raise ValueError("Summary stage mismatch")
    return True


if __name__ == "__main__":
    verify()
