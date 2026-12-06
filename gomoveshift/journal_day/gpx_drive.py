"""The day's GPSLogger files from a Google Drive folder, copied to a local folder.

GPSLogger for Android uploads its GPX files to a Drive folder at set intervals. A
file belongs to the day when its name carries one of the day's dates (GPSLogger
names files by date: ``20261205.gpx``, ``20261205093000.gpx``, ``2026-12-05...``)
or Drive last changed it on one of those dates or the day after (a late upload).
Only those are read, never more than ``MAX_FILES``, each at most ``MAX_BYTES``.

The reader is read-only: ``publishing.day_reels.RcloneDrive``, signed in with the
``drive.readonly`` sign-in ``gomoveshift day-reels authorize`` saves (the pipeline's
own upload token has the ``drive.file`` scope, which sees only the files the
pipeline itself made, so it cannot list GPSLogger's uploads). The folder is the
GPSLogger folder's own Drive id, given with ``--gpx-drive-folder``.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from pathlib import Path

from .. import drive_names

MAX_FILES = 48
MAX_BYTES = 20 * 1024 * 1024
_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,200}\.gpx", re.IGNORECASE)


def for_days(entries, days) -> list[dict]:
    """The entries (``{"name", "mod_time"}``) that belong to ``days`` (dates)."""
    days = sorted(set(days))
    if not days:
        return []
    marks = {d.strftime("%Y%m%d") for d in days} | {d.isoformat() for d in days}
    late = set(days) | {d + timedelta(days=1) for d in days}
    chosen = []
    for entry in entries:
        name = entry["name"]
        changed = None
        try:
            changed = datetime.fromisoformat(entry.get("mod_time", "").replace("Z", "+00:00"))
        except ValueError:
            changed = None
        if any(m in name for m in marks) or (changed is not None and changed.date() in late):
            chosen.append(entry)
    return chosen


def fetch(drive, days: list[date], dest: Path) -> tuple[list[Path], list[str]]:
    """Copy the day's GPX files from ``drive`` (``list_entries`` and
    ``read_request``, as ``RcloneDrive`` has) into ``dest``; returns
    ``(paths, warnings)``. A file with an unsafe name, or over ``MAX_BYTES``, is left
    out with a warning; a read failure raises the reader's error, and so does a name
    that more than one of the folder's files answers to (``DriveReadError``, before
    anything is read or the old copies are cleared)."""
    entries = drive.list_entries(".gpx")
    chosen = for_days(entries, days)
    # Each file is read by its name, so a name more than one file answers to (case
    # ignored) would read one copy by chance: refuse the day's GPX before any read.
    chosen_keys = {drive_names.name_key(e["name"]) for e in chosen}
    clashes = [
        group
        for group in drive_names.ambiguous(e["name"] for e in entries)
        if drive_names.name_key(group[0]) in chosen_keys
    ]
    if clashes:
        from ..publishing.day_reels import DriveReadError

        raise DriveReadError(drive_names.refusal("GPX on Drive", clashes))
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for old in dest.glob("*.gpx"):
        old.unlink()
    warnings, paths = [], []
    if len(chosen) > MAX_FILES:
        warnings.append(
            f"GPX on Drive: {len(chosen)} files for the day; only the first {MAX_FILES} read"
        )
        chosen = chosen[:MAX_FILES]
    for entry in chosen:
        name = entry["name"]
        if not _SAFE.fullmatch(name):
            warnings.append(f"GPX on Drive: {name!r} left out: not a plain .gpx file name")
            continue
        text = drive.read_request(name)
        if len(text.encode("utf-8")) > MAX_BYTES:
            warnings.append(f"GPX on Drive: {name} left out: over {MAX_BYTES // (1024 * 1024)} MB")
            continue
        path = dest / name
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    if not chosen:
        warnings.append(
            "GPX on Drive: no file in the folder for " + ", ".join(d.isoformat() for d in days)
        )
    return paths, warnings
