#!/usr/bin/env python3
"""Decide whether a change is only a release bump, so CI can skip the test suite.

The release robot's pull request changes ``CHANGELOG.md``, folds away
``changelog.d/`` fragments and bumps the version in ``pyproject.toml`` and
``gomoveshift/__init__.py``; it carries no code (PR 1004). Testing that diff four
shards over costs ~25 minutes and finds nothing, so CI skips the shards for
exactly that shape and runs the version and changelog consistency tests instead.

``release_only(diff)`` is pure and fails closed: an empty change, an unlisted
path, any extra changed line in the two version files, a rename, a mode change,
a binary or anything it cannot parse means "run the suite".

``main`` diffs ``--base`` against ``--head`` and writes ``suite=skip`` or
``suite=run`` to ``$GITHUB_OUTPUT``. A missing, all-zero or unknown base, or any
git error, is ``suite=run``. Always exits 0 on a decision.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

CHANGELOG = "CHANGELOG.md"
FRAGMENTS = "changelog.d/"
# path -> the only line that may change in it (one removed, one added)
VERSION_LINES = {
    "pyproject.toml": re.compile(r'version = "[^"\r\n]+"'),
    "gomoveshift/__init__.py": re.compile(r'__version__ = "[^"\r\n]+"'),
}
HEADER = re.compile(r"diff --git a/(\S+) b/(\S+)")
PATH_OK = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_./-]*")
INDEX = re.compile(r"index [0-9a-f]+\.\.[0-9a-f]+( [0-7]{6})?")


def _free_path(path: str) -> bool:
    """CHANGELOG.md and any plain ``.md`` file under changelog.d/ (never code)."""
    if path == CHANGELOG:
        return True
    rest = path[len(FRAGMENTS) :]
    return (
        path.startswith(FRAGMENTS)
        and bool(rest)
        and path.endswith(".md")
        and ".." not in path.split("/")
        and PATH_OK.fullmatch(path) is not None
    )


def release_only(diff: str) -> bool:
    """True only for a pure release bump in ``git diff --unified=0 --no-renames`` text. Pure."""
    path = ""
    in_body = False
    removed: dict[str, list[str]] = {}
    added: dict[str, list[str]] = {}
    seen = 0
    for line in diff.split("\n"):
        if line == "":
            continue
        header = HEADER.fullmatch(line)
        if header:
            a, b = header.groups()
            if a != b or not (_free_path(a) or a in VERSION_LINES):
                return False
            path, in_body = a, False
            seen += 1
            continue
        if not path:
            return False
        if in_body:
            if line.startswith("@@ "):
                continue
            tag, text = line[:1], line[1:]
            if tag not in "+-" and not (tag == "\\" and _free_path(path)):
                return False
            if path in VERSION_LINES:
                if tag == "\\" or not VERSION_LINES[path].fullmatch(text):
                    return False
                (added if tag == "+" else removed).setdefault(path, []).append(text)
            continue
        if line.startswith("@@ "):
            in_body = True
        elif line.startswith(("--- ", "+++ ")) or INDEX.fullmatch(line):
            continue
        elif line.startswith(("new file mode ", "deleted file mode ")) and _free_path(path):
            continue
        else:
            return False
    if not seen:
        return False
    return all(
        len(removed.get(p, [])) == len(added.get(p, [])) == 1
        for p in VERSION_LINES
        if p in removed or p in added
    )


def decide(base: str, head: str, root: str = ".") -> str:
    """``skip`` or ``run``; every doubt is ``run``."""
    if not base or set(base) == {"0"}:
        return "run"
    out = subprocess.run(  # noqa: S603 - fixed binary, argv list, no shell
        ["git", "-C", root, "diff", "--unified=0", "--no-renames", "--no-color", base, head],  # noqa: S607
        capture_output=True,
        text=True,
    )
    if out.returncode:
        return "run"
    return "skip" if release_only(out.stdout) else "run"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default="", help="PR base sha, or the push's github.event.before")
    ap.add_argument("--head", default="HEAD")
    args = ap.parse_args(argv)
    try:
        suite = decide(args.base, args.head)
    except Exception:  # fail closed: any error runs the suite
        suite = "run"
    line = f"suite={suite}"
    print(line)
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
