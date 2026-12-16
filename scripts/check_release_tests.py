"""Publish only with complete test.yml evidence for this exact commit.

Reuses the existing push run (including a tag push), never queues fresh tests.
Missing evidence, cancelled/skipped work and API errors all leave the draft intact.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time

# A green workflow alone can contain skipped jobs. Name the critical steps too:
# an absent matrix leg or a conditionally skipped suite must not count as proof.
REQUIRED = {
    "Python Twitter tests with XKit": {"Run Twitter scraper tests"},
    "Desktop JS tests and types": {
        "Run DOM and UI logic tests", "Check UI types against the generated Rust contract",
    },
    "Desktop Rust tests": {
        "Release installation boundary ignores test selectors",
        "Native tests with the test-only fixture seams and generated UI types",
        "Install acceptance-boundary tests",
        "Rust interop matrix with disposable profile and explicit native overlay",
    },
    "Desktop Linux tests and contracts": {
        "Release installation boundary ignores test selectors",
        "Linux domain tests and generated UI contract",
        "Linux install acceptance-boundary tests",
    },
    "Desktop macOS installation and contracts": {
        "Release installation boundary ignores test selectors",
        "Native domain tests and generated UI contract",
        "macOS install update rollback and uninstall",
    },
}
for os_label in ("ubuntu-latest", "windows-latest", "macos-latest"):
    for py in ("3.10", "3.14"):
        REQUIRED[f"Python {py} on {os_label}"] = {
            "Verify installed MCP-free CLI outside the repository",
            "Run regression tests with disposable state",
            "Run scripts tests (bundle build, manifest, locked inputs, signing)",
            "Check documentation source paths and local links",
        }
        REQUIRED[f"Locked regression, Python {py} on {os_label}"] = {
            "Run locked regression tests with disposable state",
            "Check documentation source paths and local links",
        }


def api(path: str) -> dict:
    return json.loads(subprocess.check_output(["gh", "api", path], timeout=30))


def succeeded(row: dict) -> bool:
    return row.get("status") == "completed" and row.get("conclusion") == "success"


def verify_jobs(response: dict, run_id: int, sha: str) -> None:
    jobs = response["jobs"]
    if len(jobs) != response["total_count"]:
        raise SystemExit("Incomplete job listing; refusing to publish.")
    seen = set()
    for job in jobs:
        name = job["name"]
        if name not in REQUIRED:
            continue
        if (not succeeded(job) or job.get("head_sha") != sha
                or job.get("run_id") != run_id or name in seen):
            raise SystemExit(f"Missing unambiguous successful test result: {name}")
        seen.add(name)
        completed = {step["name"] for step in job.get("steps", []) if succeeded(step)}
        missing_steps = REQUIRED[name] - completed
        if missing_steps:
            raise SystemExit(f"{name}: missing successful steps: {sorted(missing_steps)}")
    if REQUIRED.keys() - seen:
        raise SystemExit(f"Missing test jobs: {sorted(REQUIRED.keys() - seen)}")


def check(repo: str, sha: str, tag: str, *, wait_seconds: int = 900) -> None:
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag) or not re.fullmatch("[0-9a-f]{40}", sha):
        raise SystemExit("Expected a release tag and its full commit SHA.")
    root = f"repos/{repo}"
    workflow = f"{root}/actions/workflows/test.yml/runs?event=push&head_sha={sha}&per_page=100"
    deadline = time.monotonic() + wait_seconds
    while True:
        runs = [r for r in api(workflow)["workflow_runs"]
                if r.get("event") == "push" and r.get("head_sha") == sha]
        if not runs:
            raise SystemExit(f"No test.yml push run for {sha}; leaving the release as a draft.")
        # Prefer the tag's own run, not an older green branch run for that commit.
        run = max(runs, key=lambda r: (r.get("head_branch") == tag, r["id"]))
        if run["status"] == "completed":
            break
        if time.monotonic() >= deadline:
            raise SystemExit(f"Timed out waiting for test run {run['id']}.")
        time.sleep(15)
    if not succeeded(run):
        raise SystemExit(f"Regression run {run['id']} did not pass: {run.get('conclusion')}")
    run_path = f"{root}/actions/runs/{run['id']}"
    verify_jobs(api(f"{run_path}/jobs?filter=latest&per_page=100"), run["id"], sha)
    # A concurrent re-run or moved tag invalidates the evidence just inspected.
    current = api(run_path)
    if (not succeeded(current) or current["head_sha"] != sha
            or current["run_attempt"] != run["run_attempt"]):
        raise SystemExit("Test run changed while checking it.")
    if api(f"{root}/commits/{tag}")["sha"] != sha:
        raise SystemExit("Release tag no longer points at the tested commit.")
    print(f"Verified {len(REQUIRED)} regression jobs in run {run['id']} for {sha}.")


if __name__ == "__main__":
    check(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"], os.environ["RELEASE_TAG"])
