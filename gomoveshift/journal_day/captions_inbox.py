"""A saved journal day's captions, left for the media bridge.

``journal-day --apply`` writes the day's reviewed captions (``captions.json``:
the Facebook caption and first comment, the Instagram caption and first comment) beside the
photos, but the media bridge drafts the day's posts from the website. So once
the site has saved the day, the captions also go into this inbox, one file per
day (``<trip>-day<N>.json``; a later save of the same day replaces it), and the
bridge reads them each cycle with ``gomoveshift journal-captions pending --json``
and puts them on that day's Facebook and Instagram drafts before the one
Approve. Nothing here posts. See ``docs/journal-day.md``.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from ..paths import gms_data_home

SCHEMA = "gms.journal_captions/v1"
PENDING_SCHEMA = "gms.journal_captions_pending/v1"
MAX_BYTES = 256 * 1024  # One day's captions are a few kilobytes.
_TRIP = re.compile(r"[a-z0-9-]{1,60}")
_NAME = re.compile(r"([a-z0-9-]{1,60})-day([1-9][0-9]{0,2})\.json")


def inbox_dir() -> Path:
    """Where ``journal-day --apply`` leaves a saved day's captions."""
    return gms_data_home() / "journal_captions" / "inbox"


def _text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"captions.json has no {field}")
    return value


def entry(captions: dict, trip: str, day: int, journal_url: str) -> dict:
    """The inbox entry for one day: its link, trip, day and the three texts."""
    if not _TRIP.fullmatch(trip or "") or not isinstance(day, int) or not 0 < day < 1000:
        raise ValueError(f"not a journal day: {trip!r} day {day!r}")
    if captions.get("journal_url") != journal_url:
        raise ValueError("captions.json is for another day than the one saved")
    facebook = captions.get("facebook") or {}
    instagram = captions.get("instagram") or {}
    doc = {
        "schema": SCHEMA,
        "trip": trip,
        "day": day,
        "journal_url": journal_url,
        "facebook": {
            "caption": _text(facebook.get("caption"), "Facebook caption"),
            "first_comment": _text(facebook.get("first_comment"), "Facebook first comment"),
        },
        "instagram": {"caption": _text(instagram.get("caption"), "Instagram caption")},
    }
    # The caption spec's Instagram first comment (the route, else the date "in full");
    # older captions.json files have none.
    comment = instagram.get("first_comment")
    if isinstance(comment, str) and comment.strip():
        doc["instagram"]["first_comment"] = comment
    return doc


def drop(inbox: Path, captions: dict, trip: str, day: int, journal_url: str) -> Path:
    """Write the day's entry atomically, replacing an older one for that day."""
    doc = entry(captions, trip, day, journal_url)
    path = Path(inbox) / f"{trip}-day{day}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(doc, stream, indent=2, sort_keys=True, ensure_ascii=False)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return path


def _read(path: Path) -> dict | None:
    """One inbox file's entry, or None when it is not one (said by the caller)."""
    match = _NAME.fullmatch(path.name)
    if not match or path.stat().st_size > MAX_BYTES:
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
            return None
        again = entry(doc, doc.get("trip"), doc.get("day"), doc.get("journal_url"))
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    if (again["trip"], str(again["day"])) != (match[1], match[2]):
        return None
    return again


def pending(inbox: Path) -> tuple[list[dict], list[str]]:
    """``(entries, skipped file names)``, in file-name order. Read-only."""
    entries, skipped = [], []
    folder = Path(inbox)
    if not folder.is_dir():
        return entries, skipped
    for path in sorted(folder.glob("*.json")):
        found = _read(path)
        if found is None:
            skipped.append(path.name)
        else:
            entries.append(found)
    return entries, skipped
