"""The interpreter a host job runs under, resolved when the job starts.

The host worker starts from the production service's current release,
``<svc>/.releases/<id>/.venv/bin/python`` with that release as its cwd (workspaces
``_ops/gms-host-worker-start.sh``), and deploys then point ``<svc>/.release`` at newer
releases. A job that starts later (one that waited for the GPU lock, or was claimed
by a worker started before the deploy) must run the release installed now: the render
gate (``release_guard``) refuses an install behind framegrade main, so a job started
on the release the worker (or the request) saw earlier is refused for code already
replaced. Nothing a job record stores names its interpreter; the launcher asks
:func:`current_release` right before it starts the job.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional, Tuple


def current_release(executable: Optional[str] = None) -> Tuple[str, str]:
    """``(python, cwd)`` for a job starting now: the service's current release's own
    ``.venv/bin/<python>`` and the release itself, resolved through ``<svc>/.release``.

    ``executable`` (default ``sys.executable``) locates the service: a release's
    ``<svc>/.releases/<id>/.venv/bin/<python>``, or the tree's ``<svc>/.venv/bin/<python>``
    from before the first release. Anywhere else (a dev checkout, tests), or when
    ``.release`` does not name a release holding that interpreter, the executable and
    the cwd as they are."""
    exe = Path(executable or sys.executable)
    here = (str(exe), os.getcwd())
    venv = exe.parent.parent
    if exe.parent.name != "bin" or venv.name != ".venv":
        return here
    home = venv.parent  # a release, or the service tree itself
    svc = home.parent.parent if home.parent.name == ".releases" else home
    link = svc / ".release"
    if not link.is_symlink():
        return here
    target = Path(os.path.realpath(link))
    python = target / ".venv" / "bin" / exe.name
    if target.parent != Path(os.path.realpath(svc / ".releases")) or not python.exists():
        return here
    return str(python), str(target)


def job_args(spec: dict) -> list[str]:
    """The arguments a launch spec runs, after the interpreter.

    A spec names no interpreter (``args``). One written by an older worker carries a
    full ``argv`` whose first item is the interpreter it resolved then: that item is
    ignored, never run. Anything else is ``ValueError``."""
    args = spec.get("args")
    if args is None and isinstance(spec.get("argv"), list) and len(spec["argv"]) >= 2:
        args = spec["argv"][1:]
    if not (isinstance(args, list) and args and all(isinstance(a, str) for a in args)):
        raise ValueError("the launch spec names no job arguments")
    return list(args)
