#!/usr/bin/env python3
"""Trusted data-only PR path comparison and fail-closed CI aggregation."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

SHA = re.compile(r"[0-9a-f]{40}")
RUN_ID = re.compile(r"[1-9][0-9]{0,19}")
# One human approval covers one exact candidate. These name the trusted job and
# environment in .github/workflows/public-tree-required.yml.
WORKFLOW_PATH = ".github/workflows/public-tree-required.yml"
APPROVAL_JOB = "Approve enforcement maintenance"
APPROVAL_ENVIRONMENT = "product-cleanliness-maintenance"


def git(root, *args):
    result = subprocess.run(
        [
            "git",
            "--no-optional-locks",
            "--literal-pathspecs",
            "-C",
            str(root),
            "-c",
            "core.fsmonitor=false",
            *args,
        ],
        capture_output=True,
    )
    if result.returncode:
        raise ValueError(f"Git {args[0]} failed (exit {result.returncode})")
    return result.stdout


def protected(name):
    # Protect both guard dependencies and the product's quality helper scripts.
    return (
        name.startswith(("tools/", "ci/", ".github/workflows/", ".github/actions/"))
        or PurePosixPath(name).name == ".gitignore"
    )


def inspect(root, base, head):
    if not SHA.fullmatch(base) or not SHA.fullmatch(head):
        raise ValueError("base/head must be explicit lowercase 40-digit commit SHAs")
    root = root.resolve(strict=True)
    actual = Path(os.fsdecode(git(root, "rev-parse", "--show-toplevel")).rstrip("\n"))
    if actual.resolve() != root:
        raise ValueError("candidate must be the exact Git root")
    for commit in (base, head):
        git(root, "cat-file", "-e", f"{commit}^{{commit}}")
    if git(root, "rev-parse", "HEAD").decode().strip() != head:
        raise ValueError("candidate checkout HEAD does not equal the requested head SHA")
    # What the PR changes is head against its merge base, not against the base
    # branch's current head: a PR that is merely behind a commit which touched
    # tools/ or ci/ would otherwise read as changing them and wait on an
    # approval its own diff never asked for (framegrade #698, 2026-11-30).
    # No common ancestor: diff against the base itself, which can only find more.
    try:
        since = git(root, "merge-base", base, head).decode().strip()
    except ValueError:
        since = base
    if not SHA.fullmatch(since):
        since = base
    changed = git(
        root,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--name-only",
        "-z",
        since,
        head,
        "--",
    ).split(b"\0")
    result = {
        "maintenance_changed": str(any(protected(os.fsdecode(p)) for p in changed if p)).lower(),
        "inspected_sha": head,
    }
    _write_outputs(result)
    return 0


def _write_outputs(result):
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as stream:
            for key, value in result.items():
                stream.write(f"{key}={value}\n")
    print(json.dumps(result, sort_keys=True))


def _approved_run(run, head, current_run):
    """True when ``run`` holds a human approval of exactly ``head``."""
    if not isinstance(run, dict) or str(run.get("id")) == str(current_run):
        return False
    if not RUN_ID.fullmatch(str(run.get("id", ""))):
        return False
    if (
        run.get("event") != "pull_request_target"
        or run.get("path") != WORKFLOW_PATH
        or run.get("head_sha") != head
    ):
        return False
    jobs = run.get("jobs")
    if not isinstance(jobs, list):
        jobs = []
    job_passed = any(
        isinstance(job, dict)
        and job.get("name") == APPROVAL_JOB
        and job.get("conclusion") == "success"
        and job.get("head_sha") == head
        for job in jobs
    )
    reviews = run.get("approvals")
    if not isinstance(reviews, list):
        reviews = []
    reviewed = any(
        isinstance(review, dict)
        and review.get("state") == "approved"
        and any(
            isinstance(env, dict) and env.get("name") == APPROVAL_ENVIRONMENT
            for env in (review.get("environments") or [])
        )
        for review in reviews
    )
    return job_passed and reviewed


def prior_approval(runs_file, head, current_run):
    """Find an earlier run of this workflow where a reviewer approved ``head``.

    Marking a draft ready, editing the title or reopening re-runs the workflow
    on the same candidate, and each run used to wait on the approval again, so
    Joe approved one change twice (framegrade #677, 2026-11-30). A new push is
    a new head SHA and still asks. Anything unreadable finds nothing, so the
    approval is asked for again: this can only ever skip a repeat ask.
    """
    if not SHA.fullmatch(head) or not RUN_ID.fullmatch(str(current_run)):
        raise ValueError("head must be a 40-digit SHA and run id a positive number")
    try:
        runs = json.loads(Path(runs_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        runs = []
    found = ""
    for run in runs if isinstance(runs, list) else []:
        if _approved_run(run, head, current_run):
            found = str(run["id"])
            break
    _write_outputs({"already_approved": str(bool(found)).lower(), "approved_run": found})
    return 0


def aggregate():
    expected = os.environ.get("EXPECTED_SHA", "")
    inspected = os.environ.get("INSPECTED_SHA", "")
    changed = os.environ.get("MAINTENANCE_CHANGED", "")
    inspection = os.environ.get("INSPECTION_RESULT", "")
    approval = os.environ.get("APPROVAL_RESULT", "")
    already = os.environ.get("ALREADY_APPROVED", "")
    approved_run = os.environ.get("APPROVED_RUN", "")
    allowed = (
        (changed == "false" and approval == "skipped")
        or (changed == "true" and approval == "success")
        or (
            changed == "true"
            and approval == "skipped"
            and already == "true"
            and bool(RUN_ID.fullmatch(approved_run))
        )
    )
    if (
        not SHA.fullmatch(expected)
        or inspected != expected
        or inspection != "success"
        or not allowed
    ):
        print(
            "cleanliness-ci: FAIL: incomplete inspection, identity, or approval",
            file=sys.stderr,
        )
        return 1
    if approval == "skipped" and changed == "true":
        print(f"cleanliness-ci: PASS: inspected {inspected}, approved in run {approved_run}")
        return 0
    print(f"cleanliness-ci: PASS: inspected {inspected}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("inspect")
    check.add_argument("--root", type=Path, required=True)
    check.add_argument("--base-sha", required=True)
    check.add_argument("--head-sha", required=True)
    commands.add_parser("aggregate")
    prior = commands.add_parser("prior-approval")
    prior.add_argument("--runs", type=Path, required=True)
    prior.add_argument("--head-sha", required=True)
    prior.add_argument("--run-id", required=True)
    args = parser.parse_args()
    try:
        if args.command == "aggregate":
            return aggregate()
        if args.command == "prior-approval":
            return prior_approval(args.runs, args.head_sha, args.run_id)
        return inspect(args.root, args.base_sha, args.head_sha)
    except (OSError, ValueError) as error:
        print(f"cleanliness-ci: ERROR: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
