"""Git operations for the publish-journal replay-pending sweep.

Lives in :mod:`gomoveshift.pipeline` so the CLI handler can extend its
replay mode with ``--auto-commit`` / ``--auto-push`` without growing
shell-out logic in two places.

Design contract:

- **Skip-on-dirty, never auto-stash.** If the target repo has uncommitted
  changes to any tracked file, the sweep refuses to write a commit and
  logs the conflict. Untracked files do NOT count as dirty (they're
  typically WIP scratch artifacts).
- **Per-repo grouping.** Multiple journey files in the same git repo
  collapse into one commit, not one per journey, to keep the history
  legible and the push count small.
- **Push failures are loud.** No retry, no rebase. A non-zero exit is the
  signal the operator's cron alerting should fire on.
- **A held push is never forgotten.** A commit the operator's ``publish-hold`` kept local is
  remembered (:func:`held_push_repos`); every later run with ``--auto-push`` pushes it once the
  hold is gone (:func:`push_held_commits`), whether or not that run has anything new to commit.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

#: Repos whose push an operator hold kept local, in the GMS data home (survives a reboot).
HELD_PUSH_FILE = "website-push-held.json"


class GitOpError(RuntimeError):
    """Raised on any git subprocess failure during the replay sweep."""


@dataclass
class CommitResult:
    repo_root: Path
    commit_sha: Optional[str]  # None when nothing was committed (no diff after stage)
    pushed: bool
    skipped_reason: Optional[str] = None  # "dirty", "no changes", etc.


def git_toplevel(path: Path) -> Optional[Path]:
    """Return the git working-tree root for ``path``, or None when not in a repo.

    Accepts either a file or directory; ``git -C`` requires a directory so
    we resolve the parent dir for file paths (or use the path itself when
    it's a dir).
    """
    cwd = path if path.is_dir() else path.parent
    try:
        result = _run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"])
    except GitOpError:
        return None
    return Path(result.strip())


def is_tracked_dirty(repo_root: Path) -> bool:
    """True iff the working tree has uncommitted changes to tracked files.

    Untracked files are NOT dirty under this definition: a stray WIP file
    elsewhere in the repo should not block a journey flush.
    """
    # `git diff --quiet` exits 1 iff there are unstaged changes to tracked files.
    # `git diff --cached --quiet` exits 1 iff there are staged but uncommitted
    # changes. Either signal means dirty.
    unstaged = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--quiet"],
        check=False,
    )
    if unstaged.returncode == 1:
        return True
    staged = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--cached", "--quiet"],
        check=False,
    )
    return staged.returncode == 1


def commit_paths(
    repo_root: Path,
    paths: list[Path],
    message: str,
    push: bool,
) -> CommitResult:
    """Stage ``paths``, commit with ``message``, optionally push.

    Caller is responsible for verifying ``is_tracked_dirty`` BEFORE writing
    the paths — by the time we get here, the only diff against HEAD should
    be the paths we wrote.

    Returns a :class:`CommitResult`. ``commit_sha=None`` means the stage
    produced no actual diff (idempotent re-run of a flush that was already
    committed); this is treated as success, not error.
    """
    if not paths:
        return CommitResult(
            repo_root=repo_root, commit_sha=None, pushed=False, skipped_reason="no paths"
        )

    rel = [str(p.relative_to(repo_root)) for p in paths]
    _run(["git", "-C", str(repo_root), "add", "--", *rel])

    # If nothing actually changed (idempotent re-run), commit would error.
    diff = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--cached", "--quiet"],
        check=False,
    )
    if diff.returncode == 0:
        # Nothing new, but a commit an earlier hold kept local still goes out.
        pushed = bool(push) and push_pending(repo_root) > 0
        return CommitResult(
            repo_root=repo_root,
            commit_sha=None,
            pushed=pushed,
            skipped_reason="no diff after stage",
        )

    _run(["git", "-C", str(repo_root), "commit", "-m", message])
    sha = _run(["git", "-C", str(repo_root), "rev-parse", "HEAD"]).strip()

    pushed = False
    if push:
        # The website is a publish surface: the operator's global ``publish-hold`` keeps the commit
        # local (the next push after the hold is lifted carries it) and says so, loudly.
        from ..operator_hold import publish_hold

        held = publish_hold()
        if held:
            _remember_held(repo_root)
            raise GitOpError(f"committed {sha[:7]} in {repo_root} but did not push: {held}")
        # Loud failure: let GitOpError bubble; the caller turns it into a
        # cron-visible non-zero exit. Pull-rebase is intentionally NOT done
        # here — silently rebasing journey commits onto unseen remote work
        # would mask conflicts a human should resolve.
        _run(["git", "-C", str(repo_root), "push"])
        _forget_held(repo_root)
        pushed = True

    return CommitResult(repo_root=repo_root, commit_sha=sha, pushed=pushed)


def _held_file() -> Path:
    from ..paths import gms_data_home

    return gms_data_home() / HELD_PUSH_FILE


def held_push_repos() -> List[Path]:
    """Repos with a commit an operator hold kept local (``[]`` when none, or unreadable)."""
    try:
        entries = json.loads(_held_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [Path(e) for e in entries if isinstance(e, str)] if isinstance(entries, list) else []


def _write_held(repos: List[Path]) -> None:
    path = _held_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted({str(r) for r in repos})), encoding="utf-8")
    os.replace(tmp, path)


def _remember_held(repo_root: Path) -> None:
    repos = held_push_repos()
    if Path(repo_root) not in repos:
        _write_held([*repos, Path(repo_root)])


def _forget_held(repo_root: Path) -> None:
    repos = held_push_repos()
    if Path(repo_root) in repos:
        _write_held([r for r in repos if r != Path(repo_root)])


def unpushed_commits(repo_root: Path) -> int:
    """Commits on the branch its remote has not got: ``@{u}..HEAD``; every commit when the branch
    has a remote configured but nothing there yet; 0 with no remote to push to, or no commit."""
    root = str(repo_root)
    ahead = subprocess.run(
        ["git", "-C", root, "rev-list", "--count", "@{u}..HEAD"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if ahead.returncode == 0:
        return int(ahead.stdout.strip() or 0)
    branch = subprocess.run(
        ["git", "-C", root, "symbolic-ref", "--quiet", "--short", "HEAD"],
        capture_output=True, text=True, check=False,
    ).stdout.strip()  # fmt: skip
    remote = subprocess.run(
        ["git", "-C", root, "config", f"branch.{branch}.remote"],
        capture_output=True, text=True, check=False,
    ).stdout.strip()  # fmt: skip
    if not branch or not remote:
        return 0
    every = subprocess.run(
        ["git", "-C", root, "rev-list", "--count", "HEAD"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    return int(every.stdout.strip() or 0) if every.returncode == 0 else 0


def push_pending(repo_root: Path) -> int:
    """Push the commits ``repo_root`` holds that its remote has not got; return how many. Still
    under the operator's hold they stay local and :class:`GitOpError` says so (and the repo stays
    remembered); a failed push raises it too."""
    count = unpushed_commits(repo_root)
    if count == 0:
        _forget_held(repo_root)
        return 0
    from ..operator_hold import publish_hold

    held = publish_hold()
    if held:
        _remember_held(repo_root)
        raise GitOpError(f"{count} local commit(s) in {repo_root} not pushed: {held}")
    _run(["git", "-C", str(repo_root), "push"])
    _forget_held(repo_root)
    return count


def push_held_commits(skip: Optional[List[Path]] = None) -> List[str]:
    """Every remembered held repo (:func:`held_push_repos`) not in ``skip``: push what it still
    holds. Returns one line per repo pushed; raises :class:`GitOpError` for the first that cannot
    go (the rest are tried on the next run)."""
    done = []
    skipped = {Path(r) for r in (skip or [])}
    for repo_root in held_push_repos():
        if repo_root in skipped:
            continue
        if not repo_root.is_dir():
            _forget_held(repo_root)  # the clone is gone: nothing left to push from it
            continue
        count = push_pending(repo_root)
        if count:
            done.append(f"Pushed {count} held commit(s) in {repo_root}")
    return done


def _run(cmd: list[str]) -> str:
    """Run a git command, raising :class:`GitOpError` on non-zero exit.

    Captures both stdout and stderr so the error message names the actual
    failure rather than the operator's invocation.
    """
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise GitOpError(
            f"git command failed (rc={result.returncode}): {' '.join(cmd)}\n"
            f"stdout: {result.stdout.strip()}\nstderr: {result.stderr.strip()}"
        )
    return result.stdout
