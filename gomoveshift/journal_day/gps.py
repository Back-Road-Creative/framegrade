"""Each photo's Google-route GPS (source 3 of 4), settled before the day's Approve.

The order of sources is ``track``'s: the GPX track at the photo's capture time,
else a voice note's time, else the Google route here, else the day's county. Notes
are never a source of where a photo is. Google GPS comes ONLY from Google Photos
full-original downloads, the folder named by ``--gps-originals`` (it may be the
photos folder itself): a photo's EXIF GPS counts when the file is one of them (same
sha256), or when an original of the same file name and capture time carries it.
Coordinates in any other copy (an email attachment, whose location Android removes;
a Drive or Media Bridge upload) are ignored, whatever they say. The fallback is
``gps-sidecar.json``: one entry per photo, written by whoever read the photo's
Google Photos map pin (or its original's EXIF)::

    {"schema": "gms.gps_sidecar/v1",
     "photos": [{"file": "PXL_0001.jpg", "sha256": "<64 hex>", "lat": 0.0, "lon": 0.0,
                 "source": "google-photos-pin", "read_at": "<ISO-8601 with a UTC offset>"}]}

An entry names its photo by ``file``, by ``sha256`` or both (a sha256 that does not
match the named file means the entry is for another photo, and it is not used).
Coordinates of (0, 0) are missing, never a place; with the day's route bounds known,
a fix outside them is not used either. EXIF wins over the sidecar.

What was used for each photo, and from where, is written to ``gps.json`` in the
day's artifacts, so place naming knows how sure it is: a track fix (``gpx-track``),
a voice note's (``voice-note``, flagged as possibly lagging), a camera fix
(``exif``) or a map pin a person read (``google-photos-pin``). A photo with none
has source ``none`` and takes the day's county; ``build`` says so for every such
photo that goes out, before the Approve ("no GPS for N photo(s): time order and
county used").
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime
from pathlib import Path

SIDECAR_NAME = "gps-sidecar.json"
SIDECAR_SCHEMA = "gms.gps_sidecar/v1"
RECORD_NAME = "gps.json"
RECORD_SCHEMA = "gms.day_gps/v1"
EXIF = "exif"
PIN = "google-photos-pin"
NONE = "none"
SOURCES = (EXIF, PIN)
_SHA256 = re.compile(r"[0-9a-f]{64}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def usable(lat, lon) -> bool:
    """A real fix: finite, on the globe, and not the zeroed (0, 0) a stripped photo carries."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return False
    if (lat, lon) == (0.0, 0.0):
        return False
    return -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0


def load_sidecar(path: Path | None) -> tuple[list[dict], list[str]]:
    """``(entries, warnings)`` from a sidecar file; ``([], [])`` when there is none.
    A file that is not a ``gms.gps_sidecar/v1`` object raises ``ValueError`` (the day
    stops: a sidecar someone wrote must not be half-read). A bad entry is left out with
    a warning naming it."""
    if path is None or not Path(path).is_file():
        return [], []
    name = Path(path).name
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{name}: unreadable ({exc})") from None
    if not isinstance(doc, dict) or doc.get("schema") != SIDECAR_SCHEMA:
        raise ValueError(f"{name}: not a {SIDECAR_SCHEMA} object")
    rows = doc.get("photos")
    if not isinstance(rows, list):
        raise ValueError(f"{name}: photos must be a list")
    entries, warnings = [], []
    for index, row in enumerate(rows, 1):
        label = f"{name} entry {index}"
        if not isinstance(row, dict):
            warnings.append(f"{label} left out: not an object")
            continue
        file = row.get("file") or ""
        sha = row.get("sha256") or ""
        if file:
            label = f"{label} ({file})"
        if not isinstance(file, str) or "/" in file or "\\" in file:
            warnings.append(f"{label} left out: file must be a bare file name")
            continue
        if sha and (not isinstance(sha, str) or not _SHA256.fullmatch(sha)):
            warnings.append(f"{label} left out: sha256 must be 64 lower-case hex digits")
            continue
        if not file and not sha:
            warnings.append(f"{label} left out: it names no photo (file or sha256)")
            continue
        if row.get("source") not in SOURCES:
            warnings.append(f"{label} left out: source must be one of {', '.join(SOURCES)}")
            continue
        if not usable(row.get("lat"), row.get("lon")):
            warnings.append(f"{label} left out: no usable lat/lon (zeroed or out of range)")
            continue
        read_at = row.get("read_at")
        try:
            when = datetime.fromisoformat(read_at) if isinstance(read_at, str) else None
        except ValueError:
            when = None
        if when is None or when.tzinfo is None:
            warnings.append(f"{label} left out: read_at must be ISO-8601 with a UTC offset")
            continue
        entries.append(
            {
                "file": file,
                "sha256": sha,
                "lat": round(float(row["lat"]), 6),
                "lon": round(float(row["lon"]), 6),
                "source": row["source"],
                "read_at": read_at,
            }
        )
    return entries, warnings


def inside(point, bounds) -> bool:
    """``point`` within ``bounds`` = (south, west, north, east); any point when unknown."""
    if not bounds:
        return True
    south, west, north, east = bounds
    return south <= point[0] <= north and west <= point[1] <= east


def parse_bounds(text: str) -> tuple:
    """``"S,W,N,E"`` in degrees -> a bounds tuple. Raises ``ValueError``."""
    try:
        south, west, north, east = (float(v) for v in text.split(","))
    except ValueError:
        raise ValueError(f"{text!r}: expected S,W,N,E in degrees") from None
    if not (-90 <= south < north <= 90 and -180 <= west < east <= 180):
        raise ValueError(f"{text!r}: expected S<N and W<E inside the globe")
    return (south, west, north, east)


def read_originals(folder: Path | None) -> list[dict]:
    """The Google Photos full-original downloads in ``folder``: each file's name,
    sha256, EXIF capture time and usable EXIF GPS (None when it has none)."""
    if folder is None:
        return []
    from .photos import list_photos, read_exif

    rows = []
    for path in list_photos(folder):
        taken, point = read_exif(path)
        rows.append(
            {
                "file": path.name,
                "sha256": sha256_file(path),
                "taken": taken,
                "gps": point if point and usable(*point) else None,
            }
        )
    return rows


def _original_fix(photo, sha, by_osha, by_oname, warnings):
    """``(gps, original's file name)`` for ``photo`` from the Google Photos originals:
    the same file (sha256), else the original of the same name and capture time."""
    original = by_osha.get(sha)
    if original is None and photo.id in by_oname:
        named = by_oname[photo.id]
        if photo.taken and named["taken"] and named["taken"] != photo.taken:
            warnings.append(
                f"{photo.id}: the original of that name was taken at another time; its GPS "
                "is not used"
            )
        else:
            original = named
    if original is None or not original["gps"]:
        return None, original["file"] if original else ""
    return original["gps"], original["file"]


def resolve(photos, entries, bounds=None, originals=None) -> tuple[dict, list[str]]:
    """Settle each photo's GPS in place (``photo.gps``, ``photo.gps_source``,
    ``photo.sha256``) and return ``(records by photo id, warnings)``.

    EXIF GPS counts only from the Google Photos ``originals`` (:func:`read_originals`):
    the photo's own when it is one of them, else its same-named original's. A photo's
    own coordinates from anywhere else are ignored. Then the sidecar entry whose sha256
    matches the file, else the one named by file name (unless it carries another
    file's sha256). Every other photo has none. With the day's route ``bounds`` known,
    a fix outside them is not used (said in a warning)."""
    by_sha = {e["sha256"]: e for e in entries if e["sha256"]}
    by_name = {e["file"]: e for e in entries if e["file"]}
    by_osha = {o["sha256"]: o for o in originals or []}
    by_oname = {o["file"]: o for o in originals or []}
    used, records, warnings, ignored = set(), {}, [], []
    for photo in photos:
        sha = sha256_file(photo.path)
        photo.sha256 = sha
        own = photo.gps
        photo.gps, original = _original_fix(photo, sha, by_osha, by_oname, warnings)
        entry = by_sha.get(sha)
        if entry is None and photo.id in by_name:
            named = by_name[photo.id]
            if named["sha256"] and named["sha256"] != sha:
                warnings.append(
                    f"{SIDECAR_NAME}: the entry for {photo.id} carries another file's sha256; "
                    "not used"
                )
                used.add(id(named))
            else:
                entry = named
        if entry is not None:
            used.add(id(entry))
        record = {"file": photo.id, "sha256": sha, "lat": None, "lon": None}
        if original:
            record["original"] = original
        if own and not photo.gps:
            ignored.append(photo.id)
            record["ignored"] = (
                "the file's own EXIF GPS: not a Google Photos full original (--gps-originals)"
            )
        if photo.gps and not inside(photo.gps, bounds):
            warnings.append(
                f"{photo.id}: EXIF GPS {photo.gps} is outside the day's route; not used"
            )
            photo.gps = None
        if entry is not None and not inside((entry["lat"], entry["lon"]), bounds):
            warnings.append(
                f"{SIDECAR_NAME}: the fix for {photo.id} is outside the day's route; not used"
            )
            entry = None
        if photo.gps and usable(*photo.gps):
            photo.gps_source = EXIF
            record.update(lat=photo.gps[0], lon=photo.gps[1], source=EXIF, read_at=None)
            if entry is not None:
                record["note"] = f"{SIDECAR_NAME} entry not used: the photo's own EXIF GPS wins"
        elif entry is not None:
            photo.gps = (entry["lat"], entry["lon"])
            photo.gps_source = entry["source"]
            record.update(
                lat=entry["lat"], lon=entry["lon"], source=entry["source"], read_at=entry["read_at"]
            )
        else:
            photo.gps = None
            photo.gps_source = NONE
            record.update(source=NONE, read_at=None)
        records[photo.id] = record
    for entry in entries:
        if id(entry) not in used:
            what = entry["file"] or entry["sha256"][:12] + "..."
            warnings.append(f"{SIDECAR_NAME}: no photo in the folder matches the entry for {what}")
    if ignored:
        warnings.append(
            f"GPS ignored for {', '.join(ignored)}: GPS is taken only from Google Photos "
            "full-original downloads (--gps-originals), never from an email attachment or "
            "a Drive or Media Bridge upload"
        )
    return records, warnings


def record_doc(records: dict, sidecar: Path | None, originals: Path | None = None) -> dict:
    """The ``gps.json`` artifact: each photo's GPS and its source."""
    return {
        "schema": RECORD_SCHEMA,
        "originals": str(originals) if originals else "",
        "sidecar": str(sidecar) if sidecar and Path(sidecar).is_file() else "",
        "photos": [records[k] for k in sorted(records)],
    }


def missing_note(names: list[str]) -> str:
    """The detail of the pre-Approve alert for photos that go out with no GPS."""
    return (
        f"{', '.join(names)}: no GPX track point within the match window, no voice note, "
        f"no GPS from a Google Photos full original (or it is zeroed) and no {SIDECAR_NAME} "
        "entry, so they take the day's county; to place them, add the day's GPSLogger "
        "files (--gpx-dir or --gpx-drive-folder), download the full originals from Google "
        f"Photos (--gps-originals) or add their map pins to {SIDECAR_NAME}, and run again "
        "before the Approve"
    )
