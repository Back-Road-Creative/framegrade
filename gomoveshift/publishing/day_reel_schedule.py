"""When a day reel posts: about three hours after its journal day's photo post went
live, at a brand calendar slot, never "now" (owner rules R11 and R2).

The photo post (Facebook and Instagram, one approval) is published by the media
bridge through its own copy of the social queue. That spool is the only record of
when the post went live: its Facebook and Instagram rows carry the journal day link
as their first comment and a ``published_at`` once the platform took it.
``GMS_PHOTO_POST_QUEUE_DB`` names that spool; :func:`photo_post_live_at` reads it
read-only and takes the EARLIEST confirmed time of either platform, so a day posted
on Instagram alone books too. Until one of them is confirmed live the reel waits and
its time is never guessed. While the spool can't be read, or the day's photo post is
parked with no confirmed outcome (needs a person, or an Instagram check is pending),
the wait says so at once: ``photo_post_live_at`` raises :class:`PhotoPostUnknownError`
and the drain records a ``photo_post_unknown`` alert (pushed to the owner) with that
plain reason, not a day later. A photo
post published outside the bridge (from a browser) never reaches the spool: the
request's ``photo_post_at`` (:func:`owner_stated_time`) stands in for it, only while
the spool can be read and has no published row for the day, and the outcome says the
time was owner-stated.

The slot is the first free brand shorts hour (every region's ``shorts_times`` in
``seo.cadence``, in the cadence's own time zone) at or after the latest of: photo
post + :data:`PHOTO_POST_GAP`, the request's own ``at``, and now. A slot another day
reel already holds is skipped: two reels never share one slot. A reel the owner
approves after its slot moves the same way (:func:`late_slot_finder`), never posts
at once.

Reels are also kept apart: no two different reels go out within :data:`REEL_SPACING` of
each other on one platform (owner, 2026-12-05: a reel needs 2 to 3 hours alone before
the next one cuts it off). The slot finder skips any slot that close to a reel already
queued, counting EVERY short-form delivery on the queue (day reels, ``enqueue-asset``
reels and pipeline Shorts; the queue holds shorts only, long-forms are booked
elsewhere), and ``queue_time`` refuses a reel booked inside that gap on any route
(:func:`spacing_conflict`). The same reel on Facebook, Instagram and YouTube at one
time is not a conflict.
"""

from __future__ import annotations

import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional, Set, Tuple

#: How long after its photo post a day reel goes out (owner, R11: "about 3 hours").
PHOTO_POST_GAP = timedelta(hours=3)
#: Least gap between two different reels on one platform. JP, 2026-12-05: "the Irish
#: sheep reel got about 1,000 YouTube views fast, but the next reel probably cut it off.
#: Space reels so each one gets 2 to 3 hours before the next goes out, and build that
#: spacing into the schedule as a gate." 2 hours is the lower bound.
REEL_SPACING = timedelta(hours=2)
#: The media bridge's social queue (``<state>/framegrade-publication/social_queue.sqlite3``).
PHOTO_POST_QUEUE_ENV = "GMS_PHOTO_POST_QUEUE_DB"
#: Days searched ahead for a slot; a cadence with any shorts hour finds one on day 0 or 1.
_SLOT_SEARCH_DAYS = 8


#: Photo post statuses that mean "sent or stuck, outcome not known" -> plain words.
_PARKED = {
    "needs_operator": "it needs a person to check whether it went out",
    "awaiting_ig_reconcile": "Instagram has not confirmed it went out yet",
    "failed_permanent": "it failed and will not be retried",
}


class PhotoPostUnknownError(LookupError):
    """The photo post's live time can't be read; the message says why."""


class NoReelSlotError(RuntimeError):
    """The brand cadence names no shorts hour to post a reel at."""


def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def photo_post_live_at(journal_url: str, db_path: Optional[Path] = None) -> Optional[datetime]:
    """When the photo post linking ``journal_url`` went live (the earlier of its
    Facebook and Instagram posts, whichever the spool confirms), or None while neither
    has. Raises :class:`PhotoPostUnknownError` when the spool is not configured or
    can't be read, or when neither post is confirmed and one is parked with no known
    outcome (the reel waits; nothing is guessed, and the reason is plain)."""
    if db_path is None:
        raw = os.environ.get(PHOTO_POST_QUEUE_ENV, "").strip()
        if not raw:
            raise PhotoPostUnknownError(
                f"{PHOTO_POST_QUEUE_ENV} is not set, so the photo post's live time can't be read"
            )
        db_path = Path(raw).expanduser()
    if not Path(db_path).is_file():
        raise PhotoPostUnknownError(f"the photo post queue {db_path} does not exist")
    link = journal_url.strip()
    # "#day-1" must never match the "#day-12" post: the link ends at a non-digit.
    same_day = re.compile(re.escape(link) + r"(?![0-9])")
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT first_comment_text, published_at FROM deliveries "
                "WHERE platform IN ('facebook', 'instagram') AND status='published' "
                "AND published_at IS NOT NULL AND instr(first_comment_text, ?) > 0",
                (link,),
            ).fetchall()
            parked = []
            if not rows:
                parked = conn.execute(
                    "SELECT platform, status, first_comment_text FROM deliveries "
                    "WHERE platform IN ('facebook', 'instagram') AND status IN (?, ?, ?) "
                    "AND instr(first_comment_text, ?) > 0",
                    (*_PARKED, link),
                ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise PhotoPostUnknownError(f"the photo post queue {db_path} can't be read: {exc}")
    times = []
    for comment, published in rows:
        if not same_day.search(comment or ""):
            continue
        try:
            times.append(_aware(datetime.fromisoformat(published)))
        except (TypeError, ValueError):
            raise PhotoPostUnknownError(
                f"the photo post queue {db_path} has an unreadable published_at {published!r}"
            ) from None
    if not times:
        stuck = sorted({f"{p} ({_PARKED[st]})" for p, st, c in parked if same_day.search(c or "")})
        if stuck:
            raise PhotoPostUnknownError(
                "the day's photo post is not confirmed live: " + ", ".join(stuck)
            )
    return min(times) if times else None


def owner_stated_time(value) -> datetime:
    """A time the owner states (a request's ``photo_post_at``), in UTC. It must be
    ISO-8601 with a UTC offset: a time with none is never read in any zone. Raises
    ``ValueError`` saying what is wrong."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{value!r} is not an ISO-8601 time")
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        raise ValueError(f"{value!r} is not an ISO-8601 time") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{value!r} has no UTC offset, so whose clock it is can't be told")
    return parsed.astimezone(timezone.utc)


def slot_hours(cadence):
    """Every brand shorts hour (all regions, sorted, once each) and the cadence's zone."""
    hours = sorted({t for region in cadence.regions.values() for t in region.shorts_times})
    if not hours:
        raise NoReelSlotError("the brand cadence (seo.cadence) names no shorts_times")
    return hours, cadence.tz


def next_slot(earliest: datetime, cadence, taken: Iterable[datetime] = ()) -> datetime:
    """The first shorts hour at or after ``earliest`` that is at least
    :data:`REEL_SPACING` from every slot in ``taken`` (either side), in UTC."""
    hours, tz = slot_hours(cadence)
    held = [_aware(t).astimezone(timezone.utc) for t in taken]
    earliest = _aware(earliest)
    local = earliest.astimezone(tz)
    for offset in range(_SLOT_SEARCH_DAYS):
        day = local.date() + timedelta(days=offset)
        for hour in hours:
            slot = datetime.combine(day, hour, tzinfo=tz)
            if slot >= earliest:
                at = slot.astimezone(timezone.utc)
                if all(abs(at - other) >= REEL_SPACING for other in held):
                    return at
    raise NoReelSlotError(f"no free shorts slot within {_SLOT_SEARCH_DAYS} days of {earliest}")


def reel_slot(
    photo_live: datetime,
    now: datetime,
    cadence,
    requested: Optional[datetime] = None,
    taken: Iterable[datetime] = (),
) -> datetime:
    """The reel's post time: the first free slot at or after photo post + gap, the
    request's own time and now, whichever is latest."""
    earliest = max(_aware(photo_live) + PHOTO_POST_GAP, _aware(now))
    if requested is not None:
        earliest = max(earliest, _aware(requested))
    return next_slot(earliest, cadence, taken)


def queued_reels(conn, besides: str = ""):
    """``[(project, short_index, platform, when UTC)]`` for every short-form delivery on
    the queue that holds a slot: not shadow, not cancelled/failed_permanent, not another
    project than ``besides``. The queue carries shorts only (day reels, ``enqueue-asset``
    reels, pipeline Shorts; ``deliveries.short_index`` is a short's index), so no row
    needs telling apart. A day reel still waiting for its photo post holds no slot (its
    time is a placeholder)."""
    waiting = "awaiting_photo_post"
    try:
        rows = conn.execute(
            "SELECT project_name, short_index, platform, scheduled_at FROM deliveries "
            "WHERE project_name != ? AND shadow=0 AND status NOT IN ('cancelled', "
            "'failed_permanent') AND project_name NOT IN (SELECT project_name FROM "
            "day_reel_slot_basis WHERE basis=?)",
            (besides, waiting),
        ).fetchall()
    except sqlite3.OperationalError:  # no booking recorded yet: none waits
        rows = conn.execute(
            "SELECT project_name, short_index, platform, scheduled_at FROM deliveries "
            "WHERE project_name != ? AND shadow=0 AND status NOT IN ('cancelled', "
            "'failed_permanent')",
            (besides,),
        ).fetchall()
    out = []
    for project, index, platform, at in rows:
        try:
            when = _aware(datetime.fromisoformat(str(at))).astimezone(timezone.utc)
        except ValueError:
            continue  # an unreadable slot is held by dispatch on its own
        out.append((project, index, platform, when))
    return out


def taken_slots(conn, besides: str = "") -> Set[datetime]:
    """Every slot another reel (project not ``besides``) holds in the queue, in UTC."""
    return {when for _p, _i, _pl, when in queued_reels(conn, besides)}


def spacing_conflict(conn, project: str, short_index: int) -> Optional[str]:
    """Why reel ``(project, short_index)`` sits too close to a different reel already
    queued on the same platform (inside :data:`REEL_SPACING`), or None. Names the other
    reel, its time and the earliest allowed time. The reel's own rows never conflict, so
    one reel posted to three platforms at one time is fine. Read-only."""
    mine = [
        (r[0], _aware(datetime.fromisoformat(str(r[1]))).astimezone(timezone.utc))
        for r in conn.execute(
            "SELECT platform, scheduled_at FROM deliveries WHERE project_name=? "
            "AND short_index=? AND shadow=0 AND status NOT IN ('cancelled', "
            "'failed_permanent')",
            (project, short_index),
        )
        if r[1]
    ]
    others = [o for o in queued_reels(conn) if (o[0], o[1]) != (project, short_index)]
    for platform, when in mine:
        for other, other_index, other_platform, other_when in others:
            if other_platform != platform or abs(when - other_when) >= REEL_SPACING:
                continue
            earliest = other_when + REEL_SPACING
            hours = REEL_SPACING.total_seconds() / 3600
            return (
                f"reel spacing: {platform} slot {when.isoformat()} is within {hours:g} h of "
                f"{other} short {other_index} at {other_when.isoformat()}; the earliest "
                f"allowed time is {earliest.isoformat()}"
            )
    return None


def local_label(when: datetime, cadence) -> str:
    """``when`` in the brand cadence's own zone, for the journal and the owner."""
    return _aware(when).astimezone(cadence.tz).strftime("%a %d %b %Y %H:%M %Z")


def meta_photo_post_time(meta_live: Callable[[str], Optional[datetime]], link: str):
    """The day's photo post time read from Meta (``day_reel_live.build_photo_post_lookup``),
    or None when Meta shows no post linking ``link``. Any failed read raises
    :class:`PhotoPostUnknownError` saying so: the reel waits, loudly, never guessed."""
    try:
        found = meta_live(link)
    except PhotoPostUnknownError:
        raise
    except Exception as exc:  # noqa: BLE001 -- a failed read is unknown, never "not live"
        raise PhotoPostUnknownError(
            f"the photo post's live time could not be read from Meta: {exc}"
        ) from exc
    return _aware(found) if found is not None else None


def booking_slot_finder(
    photo_live: Callable[[str], Optional[datetime]] = photo_post_live_at,
    meta_live: Optional[Callable[[str], Optional[datetime]]] = None,
    cadence: Optional[Callable] = None,
) -> Callable[..., Optional[Tuple[str, str, str, str, str]]]:
    """``find(link, now, taken, basis)`` for a reel queued ahead of its photo post
    (``day_reel_gate.book_awaiting``): None while the photo post is not live, else
    ``(slot UTC ISO, slot in the brand zone, basis, photo live UTC ISO, note)``.

    The photo post's time comes, in order, from the media bridge spool, then (when the
    spool was read and has no row) from Meta (``meta_live``), then from the request's
    owner-stated ``photo_post_at`` (in the booking ``basis``), never guessed: a spool or
    Meta read that fails, or a stated time that can't be used, raises
    :class:`PhotoPostUnknownError`; a stated time still in the future is "not live yet".
    The slot is the first free brand slot at least :data:`PHOTO_POST_GAP` after it, not
    before ``now`` nor the request's own ``at`` (``basis['floor_at']``)."""
    read_cadence = cadence or default_cadence

    def find(link: str, now: datetime, taken: Iterable[datetime], basis: Optional[dict] = None):
        basis = basis or {}
        how, note = "spool", ""
        live = photo_live(link)
        if live is None and meta_live is not None:
            live = meta_photo_post_time(meta_live, link)
            how, note = "meta", f"photo post live time {{}} read from Meta ({link})"
        if live is None and basis.get("photo_post_at") is not None:
            try:
                live = owner_stated_time(basis["photo_post_at"])
            except ValueError as exc:
                raise PhotoPostUnknownError(f"photo_post_at can't be used: {exc}") from None
            if live > _aware(now):
                return None
            how = "owner_stated"
            note = "photo post live time {} is owner-stated (photo_post_at)"
        if live is None:
            return None
        floor = None
        if basis.get("floor_at"):
            try:
                floor = _aware(datetime.fromisoformat(str(basis["floor_at"])))
            except ValueError:
                raise PhotoPostUnknownError(
                    f"the reel's own time {basis['floor_at']!r} is unreadable"
                ) from None
        brand = read_cadence()
        slot = reel_slot(live, now, brand, requested=floor, taken=taken)
        live_iso = _aware(live).astimezone(timezone.utc).isoformat()
        return (
            slot.isoformat(), local_label(slot, brand), how, live_iso,
            note.format(live_iso) if note else "",
        )  # fmt: skip

    return find


def late_slot_finder(
    photo_live: Callable[[str], Optional[datetime]] = photo_post_live_at,
    cadence: Optional[Callable] = None,
    meta_live: Optional[Callable[[str], Optional[datetime]]] = None,
) -> Callable[..., Tuple[str, str]]:
    """``find(link, now, taken, basis=None) -> (slot UTC ISO, slot in the brand zone)``
    for a reel approved after its slot: the next free slot at least
    :data:`PHOTO_POST_GAP` after the day's photo post went live, and not before now.

    The photo post's time is the spool's. When the spool was read and has no row for
    the day, ``basis`` (``day_reel_gate.slot_basis``: what the reel was booked on, plus
    its ``original_slot``) stands in, by the main gate's rules (``day_reels._reel_slot``):
    the request's ``photo_post_at`` is used (the label says it is owner-stated) unless it
    has no UTC offset, is not a time or is after ``now``, which holds; with none, a
    booking made on the spool's own time is used again, never before its original slot.
    Raises (the reel holds) when the spool can't be read, nothing above applies, or the
    cadence can't be read. With ``meta_live``, a spool with no row asks Meta first
    (:func:`meta_photo_post_time`; a failed read raises)."""
    read_cadence = cadence or default_cadence

    def find(
        link: str, now: datetime, taken: Iterable[datetime], basis: Optional[dict] = None
    ) -> Tuple[str, str]:
        live = photo_live(link)
        requested, how = None, ""
        if live is None and meta_live is not None:
            live = meta_photo_post_time(meta_live, link)
            how = " (photo post time read from Meta)" if live is not None else ""
        if live is None:
            live, requested, how = _late_basis(link, now, basis)
        brand = read_cadence()
        slot = reel_slot(live, now, brand, requested=requested, taken=taken)
        return slot.isoformat(), local_label(slot, brand) + how

    return find


def _late_basis(
    link: str, now: datetime, basis: Optional[dict]
) -> Tuple[datetime, Optional[datetime], str]:
    """``(photo post time, floor, label suffix)`` from a reel's recorded booking, for a
    late approval whose spool shows no photo post. Raises :class:`PhotoPostUnknownError`
    when the booking gives none that may be used."""
    stated = (basis or {}).get("photo_post_at")
    if stated is not None:
        try:
            live = owner_stated_time(stated)
        except ValueError as exc:
            raise PhotoPostUnknownError(f"photo_post_at can't be used: {exc}") from None
        if live > _aware(now):
            raise PhotoPostUnknownError(
                f"photo_post_at {live.isoformat()} is in the future: the photo post is not live yet"
            )
        return live, None, " (photo post time owner-stated, photo_post_at)"
    if (basis or {}).get("basis") in ("spool", "meta") and basis and basis.get("photo_live_at"):
        try:
            live = _aware(datetime.fromisoformat(str(basis["photo_live_at"])))
            original = basis.get("original_slot")
            floor = _aware(datetime.fromisoformat(str(original))) if original else None
        except ValueError:
            raise PhotoPostUnknownError(f"the reel's booking for {link} is unreadable") from None
        source = "Meta" if basis["basis"] == "meta" else "the media bridge spool"
        return live, floor, f" (photo post time as booked from {source})"
    raise PhotoPostUnknownError(f"no published photo post links {link}")


def default_cadence():
    """The brand cadence the long-forms book from (``seo_slots.waypost_cadence``)."""
    from ..pipeline.seo_slots import waypost_cadence

    return waypost_cadence(None)
