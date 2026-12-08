"""The day's phone photos from a Google Drive folder, copied to a local folder.

The phone's own files keep what a journal-page upload loses: the full-size pixels,
the camera's EXIF and a name that is the capture time (Samsung names a photo
``YYYYMMDD_HHMMSS.jpg``, and an edit of it ``YYYYMMDD_HHMMSS~2.jpg``). A file
belongs to the day when its name starts with the day's date; for one capture time,
the newest edit (the highest ``~N``) is the one taken, never the original beside it.
The folder is read up to ``MAX_DEPTH`` levels down (a trip folder with a folder per
day), never more than ``MAX_FILES`` photos, each at most ``MAX_BYTES``; what the limits leave
out, and the day's phone videos (never read here), are named in the warnings.

Two files with one name (case ignored) anywhere in the folder tree are never picked
between: the day is refused before anything is read, naming both, so the extra copy
can be removed (see ``gomoveshift.drive_names``).

The reader is read-only: ``publishing.day_reels.RcloneDrive`` with the
``drive.readonly`` sign-in ``gomoveshift day-reels authorize`` saves, as
``gpx_drive`` uses for the GPX files. The folder is given with
``--photos-drive-folder`` and the day with ``--photos-date``.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from datetime import date
from pathlib import Path

from .. import drive_names

MAX_DEPTH = 3
MAX_FILES = 60
MAX_BYTES = 80 * 1024 * 1024
SUFFIXES = (".jpg", ".jpeg", ".heic")
#: Phone videos are never read on this path (the reel is stills only); they are listed
#: only so the day can say how many were left out.
VIDEO_SUFFIXES = (".mp4", ".mov")
NAME = re.compile(
    r"(?P<stamp>(?P<day>20[0-9]{6})_(?P<time>[0-9]{6}))(?:~(?P<edit>[0-9]{1,2}))?"
    r"\.(?:jpe?g|heic)",
    re.IGNORECASE,
)


def for_day(entries, day: date) -> list[dict]:
    """The entries (``{"name", "path", "id", "mod_time", "size"}``) that are the
    day's photos: one per capture time (its newest edit), in capture-time order."""
    mark = day.strftime("%Y%m%d")
    best: dict[str, tuple] = {}
    for entry in entries:
        found = NAME.fullmatch(entry["name"])
        if not found or found["day"] != mark or not entry.get("id"):
            continue
        rank = (int(found["edit"] or 0), entry.get("mod_time", ""), entry["path"])
        held = best.get(found["stamp"])
        if held is None or rank > held[0]:
            best[found["stamp"]] = (rank, entry)
    return [best[stamp][1] for stamp in sorted(best)]


def fetch(drive, day: date, dest: Path) -> tuple[list[Path], list[str]]:
    """Copy the day's photos from ``drive`` (``list_tree`` and ``download``, as
    ``RcloneDrive`` has) into ``dest``, keeping their names; returns
    ``(paths, warnings)``. ``dest`` must hold no photo yet (no mixing with another
    source). A read failure raises the reader's error, and so does a day photo name
    more than one file answers to (``DriveReadError``, before anything is read)."""
    from . import photos as ph

    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    if ph.list_photos(dest):
        raise ValueError(f"{dest} already holds photos; the Drive photos need an empty folder")
    listed = drive.list_tree(SUFFIXES + VIDEO_SUFFIXES, MAX_DEPTH)
    mark = day.strftime("%Y%m%d")
    videos = [
        e
        for e in listed
        if e["name"].lower().endswith(VIDEO_SUFFIXES) and e["name"].startswith(mark)
    ]
    listed = [e for e in listed if not e["name"].lower().endswith(VIDEO_SUFFIXES)]
    days_own = [e for e in listed if (m := NAME.fullmatch(e["name"])) and m["day"] == mark]
    listed, clashes = drive_names.collapse_entries(
        listed, days_own, f"photos on Drive for {day.isoformat()}"
    )
    if clashes:
        from ..publishing.day_reels import DriveReadError

        raise DriveReadError(drive_names.refusal(f"photos on Drive for {day.isoformat()}", clashes))
    chosen = for_day(listed, day)
    warnings, paths, too_big = [], [], 0
    if videos:
        warnings.append(
            f"photos on Drive: {len(videos)} video(s) from {day.isoformat()} left out; "
            "this reel is photos only"
        )
    if len(chosen) > MAX_FILES:
        warnings.append(
            f"photos on Drive: {len(chosen)} for {day.isoformat()}; only the first {MAX_FILES} "
            f"read, {len(chosen) - MAX_FILES} left out"
        )
        chosen = chosen[:MAX_FILES]
    for entry in chosen:
        if entry.get("size", 0) > MAX_BYTES:
            warnings.append(
                f"photos on Drive: {entry['name']} left out: over {MAX_BYTES // (1024 * 1024)} MB"
            )
            too_big += 1
            continue
        with tempfile.TemporaryDirectory(dir=dest) as tmp:
            got = drive.download(entry["id"], Path(tmp))
            target = dest / entry["name"]
            shutil.move(str(got), target)
        paths.append(target)
    if too_big:
        warnings.append(
            f"photos on Drive: {too_big} photo(s) over {MAX_BYTES // (1024 * 1024)} MB left out"
        )
    if not paths:
        warnings.append(f"photos on Drive: no photo named {day.strftime('%Y%m%d')}_* in the folder")
    return paths, warnings
