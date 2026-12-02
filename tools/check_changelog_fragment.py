#!/usr/bin/env python3
"""Fail a pull request that changes the package but adds no release note.

The release robot (workspaces ``bin/framegrade-release-tick.py``) cuts a release
only when ``changelog.d/`` holds a fragment. A merged code change without one is
never released, so it never reaches the PC: 2026-12-01, PR 738 merged at 21:36
and nothing was cut until a fragment-only PR (739) landed at 23:03.

A pull request whose diff against ``--base`` touches ``gomoveshift/`` must add or
change a ``changelog.d/*.md`` fragment (``README.md`` does not count). Release
branches (``release/*``) fold the fragments away, so they are exempt.
Exit 0 when satisfied, 1 with the reason otherwise, 2 when git cannot answer.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import PurePosixPath

PACKAGE = "gomoveshift"
FRAGMENTS = "changelog.d"


def changed_files(base: str, head: str = "HEAD", root: str = ".") -> list[tuple[str, str]]:
    out = subprocess.run(
        ["git", "-C", root, "diff", "--name-status", "--no-renames", base, head],
        capture_output=True,
        text=True,
    )
    if out.returncode:
        raise ValueError(f"git diff {base} {head} failed: {out.stderr.strip()}")
    files = []
    for line in out.stdout.splitlines():
        status, _, path = line.partition("\t")
        files.append((status.strip(), path.strip()))
    return files


def problem(files: list[tuple[str, str]], head_ref: str = "") -> str | None:
    """None when the diff is fine, else the reason. Pure."""
    if head_ref.startswith("release/"):
        return None
    code = [p for _, p in files if PurePosixPath(p).parts[:1] == (PACKAGE,)]
    if not code:
        return None
    for status, path in files:
        pp = PurePosixPath(path)
        if (
            status in ("A", "M")
            and pp.parent.as_posix() == FRAGMENTS
            and pp.suffix == ".md"
            and pp.name != "README.md"
        ):
            return None
    return (
        f"this PR changes {len(code)} file(s) under {PACKAGE}/ (first: {code[0]}) but adds "
        f"no {FRAGMENTS}/*.md fragment, so the release robot would never release it. "
        f"Add one ({FRAGMENTS}/README.md says how)."
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", required=True, help="the PR's base commit")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--head-ref", default="", help="the PR's branch name")
    args = ap.parse_args(argv)
    try:
        files = changed_files(args.base, args.head)
    except ValueError as exc:
        print(f"check_changelog_fragment: {exc}", file=sys.stderr)
        return 2
    why = problem(files, args.head_ref)
    if why:
        print(f"::error::{why}")
        return 1
    print("release note: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
