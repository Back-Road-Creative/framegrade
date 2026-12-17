"""Used-media ledger: which photos have already gone out, so picks skip them.

Every journal day exports its picks from the day's own folder, so nothing
stopped a recap, a highlight post or a later day from reusing a photo already
posted. This ledger remembers each used photo by its 64-bit DCT pHash (the same
hash as :mod:`.photos`), so the 2048 px no-EXIF copy that went to the site,
Facebook or Instagram still matches the camera original it came from.

"Used" follows the day's own look-alike rule, not a byte match: a photo within
:data:`MATCH_BITS` of a recorded one counts as used, and so does a second shot
of the same scene (within :data:`BURST_BITS`) taken within
:data:`BURST_WINDOW_S` of a recorded photo. That second rule needs the capture
time, so each row keeps the original's EXIF time when it is known; a posted
copy has no EXIF, so a backfill from a posted folder takes the time from the
camera originals (``record_folder(..., originals=...)``).

One row per (photo, use). ``use`` says where it went, e.g.
``journal:<journey>/day-12`` or ``recap:<journey>/southwest``. A
rebuild of the same use does not exclude its own earlier picks.

Default home: ``$GMS_USED_MEDIA_DB``, else
``~/.local/share/gomoveshift/used-media.sqlite``. See docs/pipeline/192-used-media.md.
"""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from . import photos as ph

SCHEMA_VERSION = 2  # 2: capture time per row, for the second-shot rule
MATCH_BITS = ph.NEAR_DUPLICATE_BITS  # same as the day's own look-alike rule
BURST_BITS = ph.BURST_BITS
BURST_WINDOW_S = ph.BURST_WINDOW_S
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
    taken: Optional[datetime] = None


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
            "source TEXT NOT NULL, recorded_at TEXT NOT NULL, taken TEXT, "
            "PRIMARY KEY (phash, use))"
        )
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(used_media)")}
        if "taken" not in columns:  # a version 1 ledger: rows keep no time
            self.db.execute("ALTER TABLE used_media ADD COLUMN taken TEXT")
        self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def record(self, phash: int, use: str, source: str, taken: Optional[datetime] = None) -> bool:
        """Remember one used photo, with its capture time when known. False when
        that photo was already recorded for this use (first sighting wins)."""
        if not use.strip():
            raise ValueError("use must name where the photo went")
        cur = self.db.execute(
            "INSERT OR IGNORE INTO used_media (phash, use, source, recorded_at, taken) "
            "VALUES (?,?,?,?,?)",
            (
                f"{phash:016x}",
                use.strip(),
                source,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
                taken.isoformat(timespec="seconds") if taken else None,
            ),
        )
        self.db.commit()
        return cur.rowcount == 1

    def record_folder(
        self, folder: Path, use: str, originals: Path | None = None
    ) -> tuple[int, list[str]]:
        """Record every photo in ``folder`` for ``use``. Returns the count newly
        recorded and a note for each file skipped or recorded without a time.

        A posted folder has no EXIF, so give ``originals`` (the day's camera
        folder): each photo takes the capture time of the original it was
        exported from (within :data:`MATCH_BITS`), which lets later picks skip a
        second shot of the same scene too."""
        notes: list[str] = []
        source_photos: list[ph.Photo] = []
        if originals:
            for path in ph.list_photos(originals):
                try:
                    source_photos.append(ph.measure(path))
                except Exception as exc:  # one bad original must not stop a backfill
                    notes.append(f"{path.name}: unreadable original ({exc})")
        added = 0
        for path in ph.list_photos(folder):
            try:
                photo = ph.measure(path)
            except Exception as exc:  # one bad file must not stop a backfill
                notes.append(f"{path.name}: {exc}")
                continue
            taken = photo.taken
            if taken is None and source_photos:
                best = min(source_photos, key=lambda o: ph.hamming(photo.phash, o.phash))
                if ph.hamming(photo.phash, best.phash) <= MATCH_BITS:
                    taken = best.taken
                else:
                    notes.append(f"{path.name}: no matching original, recorded without a time")
            added += self.record(photo.phash, use, str(path), taken)
        return added, notes

    def forget(self, use: str) -> int:
        """Drop every row of one use (a day that was never posted). Returns the count."""
        cur = self.db.execute("DELETE FROM used_media WHERE use = ?", (use.strip(),))
        self.db.commit()
        return cur.rowcount

    def uses(self) -> list[Use]:
        rows = self.db.execute(
            "SELECT phash, use, source, recorded_at, taken FROM used_media "
            "ORDER BY recorded_at, use"
        )
        return [
            Use(int(h, 16), u, s, t, datetime.fromisoformat(k) if k else None)
            for h, u, s, t, k in rows
        ]

    def match(
        self, phash: int, taken: Optional[datetime] = None, ignore_use: str = ""
    ) -> Use | None:
        """The closest recorded use that counts as the same picture, or None.

        Same picture: within :data:`MATCH_BITS`, or within :data:`BURST_BITS`
        when both capture times are known and no more than
        :data:`BURST_WINDOW_S` apart (a second shot of the same scene).
        ``ignore_use`` skips rows of the use being rebuilt."""
        best: tuple[int, Use] | None = None
        for u in self.uses():
            if ignore_use and u.use == ignore_use:
                continue
            bits = ph.hamming(phash, u.phash)
            close = (
                taken is not None
                and u.taken is not None
                and abs((taken - u.taken).total_seconds()) <= BURST_WINDOW_S
            )
            if (bits <= MATCH_BITS or (close and bits <= BURST_BITS)) and (
                best is None or bits < best[0]
            ):
                best = (bits, u)
        return best[1] if best else None


REEL_PREFIX = "reel:"
#: A local video reel's queue project: ``day-reel-<trip>-day<n>`` (journal-day's
#: ``reel_id`` with day-reels' ``day-reel-`` prefix).
_LOCAL_REEL_PROJECT = re.compile(r"day-reel-(?P<trip>[a-z0-9][a-z0-9-]*)-day(?P<day>\d+)")


def reel_use(project: str) -> str:
    """The ledger use a local video reel's clips were recorded under, or "".

    ``day-reels discard`` forgets it: a reel that never went out must not
    refuse another day's reel made from the same clips."""
    m = _LOCAL_REEL_PROJECT.fullmatch(project or "")
    return f"{REEL_PREFIX}{m['trip']}/day-{int(m['day'])}" if m else ""


REEL_FRAME_EVERY_S = 2.0
REEL_REUSE_SHARE = 0.5  # half the sampled frames already in another reel = a reused reel


def video_frame_hashes(video: Path, every_s: float = REEL_FRAME_EVERY_S, run=None) -> list[int]:
    """pHash of one frame every ``every_s`` seconds of ``video`` (ffmpeg), so a
    reel is remembered the way photos are and its clips can't go out again."""
    import subprocess
    import tempfile

    import cv2

    run = run or subprocess.run
    with tempfile.TemporaryDirectory() as tmp:
        run(
            [
                "ffmpeg",
                "-nostdin",
                "-loglevel",
                "error",
                "-i",
                str(video),
                "-vf",
                f"fps=1/{every_s}",
                str(Path(tmp) / "f%05d.png"),
            ],
            check=True,
        )
        hashes = []
        for frame in sorted(Path(tmp).glob("f*.png")):
            gray = cv2.imread(str(frame), cv2.IMREAD_GRAYSCALE)
            if gray is not None:
                hashes.append(ph.phash(gray))
        return hashes


def reused_reel(ledger: UsedMedia, hashes: list[int], current_use: str) -> str:
    """The earlier reel whose clips make up at least :data:`REEL_REUSE_SHARE`
    of these frames, or "". Only other ``reel:`` uses count: a reel frame that
    looks like the day's journal photo is expected."""
    if not hashes:
        return ""
    reels = [u for u in ledger.uses() if u.use.startswith(REEL_PREFIX) and u.use != current_use]
    counts: dict[str, int] = {}
    for h in hashes:
        hits = {u.use for u in reels if ph.hamming(h, u.phash) <= MATCH_BITS}
        for use in hits:
            counts[use] = counts.get(use, 0) + 1
    if not counts:
        return ""
    use, n = max(counts.items(), key=lambda kv: kv[1])
    return use if n / len(hashes) >= REEL_REUSE_SHARE else ""


def mark_used(photos: list, ledger: UsedMedia, current_use: str = "") -> int:
    """Set ``used_in`` on each photo the ledger already holds; returns how many.

    Matched on the original's hash (``phash``: what a day records, and what every
    row made before photos were enhanced holds), then on the enhanced file's
    (``enhanced_phash``: what a backfill of a posted, enhanced copy holds), so
    neither kind of row is missed however far the enhance moved the hash."""
    n = 0
    for p in photos:
        hit = ledger.match(p.phash, p.taken, ignore_use=current_use)
        enhanced = getattr(p, "enhanced_phash", None)
        if hit is None and enhanced is not None:
            hit = ledger.match(enhanced, p.taken, ignore_use=current_use)
        if hit:
            p.used_in = hit.use
            n += 1
    return n
