"""Used-media ledger: which photos have already gone out, so picks skip them.

Every journal day exports its picks from the day's own folder, so nothing
stopped a recap, a highlight post or a later day from reusing a photo already
posted. This ledger remembers each used photo by its 64-bit DCT pHash (the same
hash as :mod:`.photos`), so the 2048 px no-EXIF copy that went to the site,
Facebook or Instagram still matches the camera original it came from. A photo
within :data:`MATCH_BITS` of a recorded one counts as used.

One row per (photo, use). ``use`` says where it went, e.g.
``journal:ireland-2026-11/day-12`` or ``recap:ireland-2026-11/southwest``. A
rebuild of the same use does not exclude its own earlier picks.

Default home: ``$GMS_USED_MEDIA_DB``, else
``~/.local/share/gomoveshift/used-media.sqlite``. See docs/pipeline/192-used-media.md.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import photos as ph

SCHEMA_VERSION = 1
MATCH_BITS = ph.NEAR_DUPLICATE_BITS  # same as the day's own look-alike rule
ENV = "GMS_USED_MEDIA_DB"


def default_path() -> Path:
    env = os.environ.get(ENV, "").strip()
    if env:
        return Path(env)
    return Path.home() / ".local" / "share" / "gomoveshift" / "used-media.sqlite"


@dataclass(frozen=True)
class Use:
    phash: int
    use: str
    source: str
    recorded_at: str


class UsedMedia:
    """sqlite ledger of used photos. Creates its file (and folder) on first open."""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else default_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"{self.path}: ledger version {version} is newer than this code")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS used_media (phash TEXT NOT NULL, use TEXT NOT NULL, "
            "source TEXT NOT NULL, recorded_at TEXT NOT NULL, PRIMARY KEY (phash, use))"
        )
        self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def record(self, phash: int, use: str, source: str) -> bool:
        """Remember one used photo. False when that photo was already recorded
        for this use (first sighting wins)."""
        if not use.strip():
            raise ValueError("use must name where the photo went")
        cur = self.db.execute(
            "INSERT OR IGNORE INTO used_media (phash, use, source, recorded_at) VALUES (?,?,?,?)",
            (
                f"{phash:016x}",
                use.strip(),
                source,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        self.db.commit()
        return cur.rowcount == 1

    def record_folder(self, folder: Path, use: str) -> tuple[int, list[str]]:
        """Record every photo in ``folder`` (recursively) for ``use``. Returns the
        count newly recorded and the files that could not be read."""
        added, unreadable = 0, []
        for path in ph.list_photos(folder):
            try:
                h = ph.measure(path).phash
            except Exception as exc:  # one bad file must not stop a backfill
                unreadable.append(f"{path.name}: {exc}")
                continue
            added += self.record(h, use, str(path))
        return added, unreadable

    def forget(self, use: str) -> int:
        """Drop every row of one use (a day that was never posted). Returns the count."""
        cur = self.db.execute("DELETE FROM used_media WHERE use = ?", (use.strip(),))
        self.db.commit()
        return cur.rowcount

    def uses(self) -> list[Use]:
        rows = self.db.execute(
            "SELECT phash, use, source, recorded_at FROM used_media ORDER BY recorded_at, use"
        )
        return [Use(int(h, 16), u, s, t) for h, u, s, t in rows]

    def match(self, phash: int, ignore_use: str = "") -> Use | None:
        """The closest recorded use within :data:`MATCH_BITS`, or None.
        ``ignore_use`` skips rows of the use being rebuilt."""
        best: tuple[int, Use] | None = None
        for u in self.uses():
            if ignore_use and u.use == ignore_use:
                continue
            bits = ph.hamming(phash, u.phash)
            if bits <= MATCH_BITS and (best is None or bits < best[0]):
                best = (bits, u)
        return best[1] if best else None


def mark_used(photos: list, ledger: UsedMedia, current_use: str = "") -> int:
    """Set ``used_in`` on each photo the ledger already holds; returns how many."""
    n = 0
    for p in photos:
        hit = ledger.match(p.phash, ignore_use=current_use)
        if hit:
            p.used_in = hit.use
            n += 1
    return n
