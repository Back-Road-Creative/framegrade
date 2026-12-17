"""How many long-form drive Shorts may post, per platform, summed across every long-form.

Owner decision (Dec 6 2026), from the Nov 14 - Dec 5 analytics: drive Shorts cut from the
old long-form drives earn far less than the current trip posts on Facebook (median 29 vs
211 views) and YouTube (171 vs 567), and hold up on Instagram (114 vs 56). So, in total,
however many long-forms are queued:

* **Instagram:** at most 1 drive Short a day.
* **YouTube:** at most 1 drive Short every other day.
* **Facebook:** none.

Trip posts (day reels, assets, photo posts) are never touched here: they go out as the
owner makes them. A drive Short over the cap is never dropped on Instagram or YouTube; it
rolls forward to the next day the cap allows (:func:`plan`). On Facebook, where the cap is
0, queued drive rows are cancelled (re-enqueueable if the cap is ever raised) and
``enqueue-plan`` stops writing them (:func:`refuses_platform`).

The same data showed no effect of a drive Short's distance from a trip post, nor of busy
trip days (48 trip posts: 1.05x typical views with a drive Short within 1 h, 0.93x at 6 h
or more; 0.99x on days with 2+ trip posts vs 1.02x), so :data:`OWNER_CADENCE` sets no gap
and no busy-day skip. Both stay parameters (``trip_gap_hours``, ``skip_at_trip_posts``)
so a later finding is a one-line change, enforced the same way.

Two layers, prevention first:

1. :func:`plan` / :func:`apply` run before every drain and move each queued drive row to a
   slot inside the cap (plan and row together, ``plan_title_sync.move_delivery_slot``), so
   the queue always shows when a drive Short will really go out and nothing is left to go
   late and raise a missed-slot alert.
2. :func:`gate` runs inside ``dispatch._select_due`` -- the one funnel every publish path
   goes through -- and refuses any drive row that would break the cap or spacing now,
   whatever wrote its slot.

A row is a drive Short by its project name (``<project>_lfNN``) or, because the queue holds
long-form Shorts under their base project (``nctopa-2026-03-05-rec0063``), by its record in
the row's publish-plan sidecar: a positive ``lf_index`` or a ``parent_lf_video_id`` (see
:func:`classify`). Never by title or by hand.
Days are UTC calendar days, the same clock ``dispatch._apply_daily_caps`` counts in.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from .plan_io import resolve_plan_path

logger = logging.getLogger(__name__)

DRIVE = "drive"
TRIP = "trip"
OTHER = "other"

#: ``f"{project_base}_lf{lf.index:02d}"`` (drive_phases/phase_d_*.py) -- every long-form Short.
_DRIVE_PROJECT = re.compile(r"_lf\d{2,}$")
#: Day reels (``day_reel_gate.PROJECT_PREFIX``) and owner assets (``asset_plan``).
_TRIP_PREFIXES = ("day-reel-", "asset:")

_TERMINAL = ("published", "failed_permanent", "cancelled", "missing_remote")
#: A slot is never moved to closer than this to now (as ``queue_slot_refill.MIN_LEAD``).
MIN_LEAD = timedelta(hours=1)
_SEARCH_DAYS = 400
#: A moved drive Short never lands within this of another post on the same platform: the
#: owner's rule that each reel gets about 2 h alone (framegrade #863's ``REEL_SPACING``),
#: which also keeps YouTube's one-upload-per-hour.
SEPARATION = timedelta(hours=2)


#: Per run: ``sidecar path -> {(project_name, short_index): is a drive record}``, or ``None``
#: when the file could not be read. Every function below makes its own, so a long-lived
#: process never serves a stale sidecar.
SidecarCache = Dict[str, Optional[Dict[Any, bool]]]


def _record_is_drive(record: Mapping[str, Any]) -> bool:
    """A long-form Short's record: a ``parent_lf_video_id``, or an ``lf_index`` of 1 or more.
    Asset records carry ``lf_index`` 0 and an empty parent, so they are not drive."""
    if record.get("parent_lf_video_id"):
        return True
    lf_index = record.get("lf_index")
    return isinstance(lf_index, int) and not isinstance(lf_index, bool) and lf_index > 0


def _sidecar_records(
    path: str, cache: SidecarCache, project: str = "", fallback_dirs: Any = None
) -> Optional[Dict[Any, bool]]:
    if path not in cache:
        if fallback_dirs is None:
            from ..paths import gms_output_dir

            fallback_dirs = (gms_output_dir(),)
        found = resolve_plan_path(project, path, fallback_dirs) if project else path
        try:
            raw = json.loads(Path(found or path).read_text(encoding="utf-8"))
            cache[path] = {
                (rec.get("project_name"), rec.get("short_index")): _record_is_drive(rec)
                for rec in raw["shorts"]
                if isinstance(rec, dict)
            }
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            logger.warning("drive cadence: cannot read the publish plan %s", path)
            cache[path] = None
    return cache[path]


def classify(
    project_name: Any,
    sidecar_path: Any = None,
    short_index: Any = None,
    *,
    cache: Optional[SidecarCache] = None,
    unreadable: str = OTHER,
) -> str:
    """``drive``, ``trip`` or ``other`` from the queue row.

    A ``_lfNN`` project name is drive and a trip prefix is trip, as before. Any other row
    with a ``sidecar_path`` is looked up there (``project_name`` + ``short_index``) and is
    drive when its record has an ``lf_index`` / ``parent_lf_video_id``. A sidecar that
    cannot be read, or has no such record, answers ``unreadable`` (default ``other``, with a
    warning in the log: a plan on an unmounted drive must not hold every Short that names
    it, so the row posts as it did before the cap, and ``plan`` never moves or cancels a
    row it cannot confirm). A row with no ``sidecar_path`` is ``other``."""
    name = str(project_name or "")
    if _DRIVE_PROJECT.search(name):
        return DRIVE
    if name.startswith(_TRIP_PREFIXES):
        return TRIP
    if not sidecar_path:
        return OTHER
    records = _sidecar_records(str(sidecar_path), cache if cache is not None else {}, name)
    if records is None or (name, short_index) not in records:
        return unreadable
    return DRIVE if records[(name, short_index)] else OTHER


def _kind(row: Mapping[str, Any], cache: SidecarCache, unreadable: str = OTHER) -> str:
    return classify(
        row["project_name"], row.get("sidecar_path"), row.get("short_index"),
        cache=cache, unreadable=unreadable,
    )  # fmt: skip


@dataclass(frozen=True)
class PlatformCap:
    """At most ``per_window`` drive Shorts in any ``window_days`` consecutive days."""

    per_window: int
    window_days: int = 1

    def __post_init__(self) -> None:
        if self.per_window < 0 or self.window_days < 1:
            raise ValueError(f"invalid drive cap {self}")


@dataclass(frozen=True)
class DriveCadence:
    caps: Mapping[str, PlatformCap] = field(default_factory=dict)
    #: No drive Short within this many hours of a trip post on the same platform (0: off).
    trip_gap_hours: float = 0.0
    #: No drive Short on a day with this many trip posts on the platform (None: off).
    skip_at_trip_posts: Optional[int] = None


#: The owner's cadence (Dec 6 2026). Changing it is a code change with its tests.
OWNER_CADENCE = DriveCadence(
    caps={
        "instagram": PlatformCap(per_window=1, window_days=1),
        "youtube": PlatformCap(per_window=1, window_days=2),
        "facebook": PlatformCap(per_window=0, window_days=1),
    },
    trip_gap_hours=0.0,
    skip_at_trip_posts=None,
)


def refuses_platform(
    project_name: Any,
    platform: str,
    cadence: DriveCadence = OWNER_CADENCE,
    *,
    record: Optional[Mapping[str, Any]] = None,
) -> bool:
    """True when ``enqueue-plan`` must not write this row at all: a drive Short on a
    platform whose cap is 0. ``record`` is the Short's own sidecar record, which makes a
    base-project row a drive Short the same way :func:`classify` does."""
    cap = cadence.caps.get(platform)
    if cap is None or cap.per_window != 0:
        return False
    name = str(project_name or "")
    if name.startswith(_TRIP_PREFIXES):
        return False
    return bool(_DRIVE_PROJECT.search(name)) or (record is not None and _record_is_drive(record))


# --------------------------------------------------------------------------- reading


def _utc(value: Any) -> Optional[datetime]:
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _committed(row: Mapping[str, Any], now: datetime) -> bool:
    """A row that is already on its way and cannot be moved: published, uploaded to the
    platform, or leased by a worker right now."""
    if row["status"] == "published":
        return True
    if row.get("platform_upload_id") or row.get("platform_post_id"):
        return True
    lease = _utc(row.get("lease_expires_at"))
    return bool(row.get("lease_owner")) and lease is not None and lease > now


def _when(row: Mapping[str, Any], now: datetime) -> datetime:
    """When a row went or goes out: its publish time once published, else its slot."""
    if row["status"] == "published":
        return _utc(row.get("published_at")) or _utc(row.get("scheduled_at")) or now
    return _utc(row.get("scheduled_at")) or now


def _rows(conn, platform: str) -> List[Dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM deliveries WHERE platform=? AND shadow=0 AND status NOT IN "
            "('failed_permanent','cancelled','missing_remote') ORDER BY id",
            (platform,),
        )
    ]


def _fits(days: Sequence[date], day: date, cap: PlatformCap) -> bool:
    """Would one more drive Short on ``day`` keep every window holding it within the cap?"""
    if cap.per_window == 0:
        return False
    for start_offset in range(cap.window_days):
        start = day - timedelta(days=start_offset)
        end = start + timedelta(days=cap.window_days - 1)
        if sum(1 for d in days if start <= d <= end) + 1 > cap.per_window:
            return False
    return True


TripTimes = Callable[[str], List[datetime]]


def photo_post_times(platform: str, db_path: Optional[Path] = None) -> List[datetime]:
    """The media bridge's photo posts on ``platform`` (published, or still to go), read
    read-only from ``GMS_PHOTO_POST_QUEUE_DB``. Only read when a spacing rule is on.
    Raises ``LookupError`` when the spool can't be read: the caller holds drive rows then,
    because a trip post it can't see must still come first."""
    if db_path is None:
        raw = os.environ.get("GMS_PHOTO_POST_QUEUE_DB", "").strip()
        if not raw:
            raise LookupError("GMS_PHOTO_POST_QUEUE_DB is not set")
        db_path = Path(raw).expanduser()
    if not Path(db_path).is_file():
        raise LookupError(f"the photo post queue {db_path} does not exist")
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT status, published_at, scheduled_at FROM deliveries WHERE platform=? "
                "AND shadow=0 AND status NOT IN ('failed_permanent','cancelled','missing_remote')",
                (platform,),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise LookupError(f"the photo post queue {db_path} can't be read: {exc}") from exc
    out = []
    for status, published_at, scheduled_at in rows:
        try:
            when = _utc(published_at if status == "published" and published_at else scheduled_at)
        except ValueError:
            continue
        if when is not None:
            out.append(when)
    return out


def _trip_times(conn, platform: str, now: datetime, extra: Optional[TripTimes]) -> List[datetime]:
    times = [_when(r, now) for r in _rows(conn, platform) if classify(r["project_name"]) == TRIP]
    source = photo_post_times if extra is None else extra
    if platform in ("facebook", "instagram"):
        times.extend(source(platform))
    return times


def _spacing_refusal(
    trips: Iterable[datetime], at: datetime, cadence: DriveCadence
) -> Optional[str]:
    trips = list(trips)
    if cadence.trip_gap_hours > 0:
        gap = timedelta(hours=cadence.trip_gap_hours)
        if any(abs(t - at) < gap for t in trips):
            return f"within {cadence.trip_gap_hours:g} h of a trip post"
    if cadence.skip_at_trip_posts is not None:
        same_day = sum(1 for t in trips if t.date() == at.date())
        if same_day >= cadence.skip_at_trip_posts:
            return f"{same_day} trip posts that day"
    return None


def _spacing_on(cadence: DriveCadence) -> bool:
    return cadence.trip_gap_hours > 0 or cadence.skip_at_trip_posts is not None


# --------------------------------------------------------------------------- the gate


def gate(
    conn,
    due: List[Dict[str, Any]],
    now: str,
    *,
    cadence: DriveCadence = OWNER_CADENCE,
    trip_times: Optional[TripTimes] = None,
) -> List[Dict[str, Any]]:
    """``due`` without the drive rows that may not publish now: over the platform's cap
    (counting drive Shorts already published or on their way), or breaking a spacing
    rule. Trip and other rows pass untouched. Read-only.

    With no drive row due on a capped platform the gate returns ``due`` as it came and
    never reads ``now``: callers pass ``now`` as an opaque string, so a queue with no
    drive Shorts behaves exactly as it did before this gate existed.

    A due row is a drive Short by name or by its sidecar record (:func:`classify`). A due
    row whose sidecar cannot be read, or holds no record for it, is treated as a drive
    Short: it is held on a capped platform rather than slip past the cap (the safe side).
    A published or uploaded row whose sidecar is gone is not counted against the cap."""
    cache: SidecarCache = {}
    if not any(_kind(r, cache) == DRIVE and r["platform"] in cadence.caps for r in due):
        return due
    moment = _utc(now)
    out: List[Dict[str, Any]] = []
    days_by_platform: Dict[str, List[date]] = {}
    due_ids = {r["id"] for r in due}
    trips_by_platform: Dict[str, Optional[List[datetime]]] = {}
    for row in sorted(due, key=lambda r: (_utc(r.get("scheduled_at")) or moment, r["id"])):
        platform = row["platform"]
        cap = cadence.caps.get(platform)
        if _kind(row, cache) != DRIVE or cap is None:
            out.append(row)
            continue
        if platform not in days_by_platform:
            days_by_platform[platform] = [
                _when(r, moment).date()
                for r in _rows(conn, platform)
                if _kind(r, cache, OTHER) == DRIVE
                and _committed(r, moment)
                and r["id"] not in due_ids
            ]
        days = days_by_platform[platform]
        if not _fits(days, moment.date(), cap):
            logger.info(
                "drive cadence: holding %s#%s (over the %s cap)", platform, row["id"], platform
            )
            continue
        if _spacing_on(cadence):
            if platform not in trips_by_platform:
                try:
                    trips_by_platform[platform] = _trip_times(conn, platform, moment, trip_times)
                except LookupError as exc:
                    logger.warning("drive cadence: holding %s drive rows: %s", platform, exc)
                    trips_by_platform[platform] = None
            trips = trips_by_platform[platform]
            if trips is None or _spacing_refusal(trips, moment, cadence):
                continue
        days.append(moment.date())
        out.append(row)
    keep = {r["id"] for r in out}
    return [r for r in due if r["id"] in keep]


# --------------------------------------------------------------------------- the plan


@dataclass(frozen=True)
class Move:
    delivery_id: int
    platform: str
    project_name: str
    short_index: int
    old_slot: Optional[str]
    new_slot: Optional[str]  # None: cancel (platform takes no drive Shorts)
    reason: str

    def line(self) -> str:
        what = "cancel" if self.new_slot is None else f"{self.old_slot} -> {self.new_slot}"
        return (
            f"DRIVE_CADENCE {self.platform}#{self.delivery_id} "
            f"{self.project_name}[{self.short_index}] {what} ({self.reason})"
        )


def plan(
    conn,
    now: str,
    *,
    cadence: DriveCadence = OWNER_CADENCE,
    trip_times: Optional[TripTimes] = None,
) -> List[Move]:
    """Every queued drive row that must move to keep the cap (and any spacing rule):
    each, in slot order, to the first day it fits, at its own time of day. A row already
    inside the cap keeps its slot. Committed rows (published, uploaded, leased) never
    move and count against the cap. On a platform whose cap is 0 every queued drive row
    is cancelled. Read-only."""
    moment = _utc(now)
    moves: List[Move] = []
    cache: SidecarCache = {}
    for platform, cap in sorted(cadence.caps.items()):
        rows = _rows(conn, platform)
        drives = [r for r in rows if _kind(r, cache, OTHER) == DRIVE]
        if not drives:
            continue
        fixed = [r for r in drives if _committed(r, moment)]
        movable = [
            r for r in drives
            if not _committed(r, moment) and r["status"] not in _TERMINAL and r.get("scheduled_at")
        ]  # fmt: skip
        if cap.per_window == 0:
            for r in movable:
                moves.append(
                    Move(r["id"], platform, r["project_name"], r["short_index"],
                         r["scheduled_at"], None, f"{platform} takes no drive Shorts")
                )  # fmt: skip
            continue
        days = [_when(r, moment).date() for r in fixed]
        trips: Optional[List[datetime]] = None
        if _spacing_on(cadence):
            try:
                trips = _trip_times(conn, platform, moment, trip_times)
            except LookupError as exc:
                logger.warning("drive cadence: not moving %s drive rows: %s", platform, exc)
                continue
        # Times other rows on this platform already hold.
        others = [
            _when(r, moment)
            for r in rows
            if r["status"] not in _TERMINAL and r not in movable and r.get("scheduled_at")
        ]
        for r in sorted(movable, key=lambda x: (_utc(x["scheduled_at"]), x["id"])):
            slot = _utc(r["scheduled_at"])
            day = max(slot.date(), moment.date())
            new: Optional[datetime] = None
            for _ in range(_SEARCH_DAYS):
                if _fits(days, day, cap):
                    if day == slot.date() or (slot <= moment and day == moment.date()):
                        cand = slot  # its own slot (or already due today): leave it
                    else:
                        cand = datetime.combine(day, slot.timetz())
                    while cand != slot and (
                        cand < moment + MIN_LEAD or any(abs(cand - o) < SEPARATION for o in others)
                    ):
                        cand += timedelta(hours=1)
                    if cand.date() == day and (
                        not trips or not _spacing_refusal(trips, max(cand, moment), cadence)
                    ):
                        new = cand
                        break
                day += timedelta(days=1)
            if new is None:
                logger.warning("drive cadence: no day within the cap for %s#%s", platform, r["id"])
                continue
            days.append(new.date())
            others.append(new)
            if new != slot:
                moves.append(
                    Move(r["id"], platform, r["project_name"], r["short_index"],
                         r["scheduled_at"], new.astimezone(timezone.utc).isoformat(),
                         f"{platform} drive cap {cap.per_window} per {cap.window_days} day(s)")
                )  # fmt: skip
    return moves


def apply(
    conn, now: str, *, cadence: DriveCadence = OWNER_CADENCE, write: bool = True
) -> List[Move]:
    """:func:`plan`, then (with ``write``) each move: the slot through
    ``plan_title_sync.move_delivery_slot`` (publish plan and row together), a cancel
    through ``queue.cancel_delivery``. A move the queue refuses is left for the next pass
    and the :func:`gate` still holds the row. Returns the moves planned."""
    from .plan_title_sync import move_delivery_slot
    from .queue import cancel_delivery

    moves = plan(conn, now, cadence=cadence)
    if not write:
        return moves
    for move in moves:
        try:
            if move.new_slot is None:
                cancel_delivery(conn, move.delivery_id, now=now)
            else:
                with conn:
                    move_delivery_slot(conn, move.delivery_id, move.new_slot, now=now)
        except (ValueError, OSError, sqlite3.Error) as exc:
            logger.warning("drive cadence: could not move %s: %s", move.line(), exc)
    return moves
