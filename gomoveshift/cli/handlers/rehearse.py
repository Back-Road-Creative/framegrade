"""``gomoveshift rehearse`` and ``gomoveshift drill``: a day reel end to end on a COPY of
the posting machine's data, at a simulated clock, with the network faked at the very
last call (nothing is posted, uploaded or deleted anywhere); and the same with one
failure injected. See docs/rehearsal.md.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from ...publishing.rehearsal import drills as drills_mod
from ...publishing.rehearsal.fixture import brand_now, build_fixture_day
from ...publishing.rehearsal.run import DRAIN_MINUTE, Options, rehearse, render_text
from ...publishing.rehearsal.sandbox import LiveRefusedError


def _start(args) -> datetime:
    if getattr(args, "start", None):
        moment = datetime.fromisoformat(args.start.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            raise ValueError("--start needs a UTC offset (for example 2026-12-05T02:00:00Z)")
        return moment
    return datetime.now(timezone.utc).replace(microsecond=0)


def _fixture(root: Path, start: datetime):
    today, zone = brand_now(start)
    return build_fixture_day(root, today=today, tz_name=zone)


def _in_copy(render: Path, data_root: Path, root: Path) -> Path:
    """A render inside the copy is read from the drill's own copy, so a drill that
    edits it (its receipt) never touches the copy the next drill starts from."""
    try:
        return root / render.resolve().relative_to(data_root.resolve())
    except ValueError:
        return render


def cmd_rehearse(args, config) -> int:
    """Exit 0 when every step passed, 1 when one failed, 2 when it could not run."""
    try:
        start = _start(args)
    except ValueError as exc:
        print(f"Error: {exc}")
        return 2
    minute = args.drain_minute if args.drain_minute is not None else DRAIN_MINUTE
    if args.data_root:
        if not args.day_link:
            print("Error: --data-root needs --day-link (the day the copy is rehearsed on)")
            return 2
        root, link = Path(args.data_root), args.day_link
        render = Path(args.render) if args.render else None
        scratch = None
    else:
        scratch = Path(tempfile.mkdtemp(prefix="gms-rehearsal-"))
        day = _fixture(scratch, start)
        root, link, render = day.root, day.day_link, day.render
    options = Options(render=render, start=start, drain_minute=minute)
    try:
        report = rehearse(link, root, config, options)
    except LiveRefusedError as exc:
        print(f"Error: {exc}")
        return 2
    finally:
        if scratch is not None:  # the synthetic day is the run's own; nothing else is removed
            shutil.rmtree(scratch, ignore_errors=True)
    if args.json:
        print(json.dumps(report.as_dict(), indent=2, default=str))
    else:
        print(render_text(report))
    return 0 if report.ok else 1


def cmd_drill(args, config) -> int:
    """Exit 1 when a drill failed, 0 otherwise (a pending drill is listed as PENDING),
    2 on bad arguments."""
    names = list(drills_mod.ALL) if args.all else [args.fault] if args.fault else []
    unknown = [n for n in names if n not in drills_mod.ALL]
    if not names or unknown:
        print(f"Error: name a drill or --all; drills: {', '.join(drills_mod.ALL)}")
        return 2
    try:
        start = _start(args)
    except ValueError as exc:
        print(f"Error: {exc}")
        return 2
    if args.data_root and not args.day_link:
        print("Error: --data-root needs --day-link")
        return 2
    minute = args.drain_minute if args.drain_minute is not None else DRAIN_MINUTE
    work = Path(tempfile.mkdtemp(prefix="gms-drills-"))

    def make_day(name: str) -> drills_mod.Day:
        root = work / name
        if args.data_root:
            # Every drill gets its own copy of the copy: a fault never leaks into the next.
            shutil.copytree(args.data_root, root, symlinks=True)
            render = (
                _in_copy(Path(args.render), Path(args.data_root), root) if args.render else None
            )
            return drills_mod.Day(root, args.day_link, render, start, drain_minute=minute)
        day = _fixture(root, start)
        return drills_mod.Day(day.root, day.day_link, day.render, start, drain_minute=minute)

    try:
        results = drills_mod.run_drills(names, config, make_day)
    except LiveRefusedError as exc:
        print(f"Error: {exc}")
        return 2
    finally:
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
    if args.json:
        print(json.dumps(drills_mod.as_json(results), indent=2, default=str))
    else:
        print(drills_mod.render_table(results))
    return 1 if drills_mod.failed(results) else 0
