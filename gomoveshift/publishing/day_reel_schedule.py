"""When a day reel posts: about three hours after its journal day's photo post went
live, at a brand calendar slot, never "now" (owner rules R11 and R2).

The photo post (Facebook and Instagram, one approval) is published by the media
bridge through its own copy of the social queue. That spool is the only record of
when the post went live: its Facebook row carries the journal day link as its
first comment and a ``published_at`` once Facebook took it. ``GMS_PHOTO_POST_QUEUE_DB``
names that spool; :func:`photo_post_live_at` reads it read-only. Until the photo
post is live, or while the spool can't be read, the reel waits (``day_reels`` holds
it and raises one health incident after a day); its time is never guessed.

The slot is the first brand shorts hour (every region's ``shorts_times`` in
``seo.cadence``, in the cadence's own time zone) at or after the latest of: photo
post + :data:`PHOTO_POST_GAP`, the request's own ``at``, and now.
"""

from __future__ import annotations

import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

#: How long after its photo post a day reel goes out (owner, R11: "about 3 hours").
PHOTO_POST_GAP = timedelta(hours=3)
#: The media bridge's social queue (``<state>/framegrade-publication/social_queue.sqlite3``).
PHOTO_POST_QUEUE_ENV = "GMS_PHOTO_POST_QUEUE_DB"
#: Days searched ahead for a slot; a cadence with any shorts hour finds one on day 0 or 1.
_SLOT_SEARCH_DAYS = 8


class PhotoPostUnknownError(LookupError):
    """The photo post's live time can't be read; the message says why."""


class NoReelSlotError(RuntimeError):
    """The brand cadence names no shorts hour to post a reel at."""


def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def photo_post_live_at(journal_url: str, db_path: Optional[Path] = None) -> Optional[datetime]:
    """When the photo post linking ``journal_url`` went live on Facebook, or None
    while it has not. Raises :class:`PhotoPostUnknownError` when the spool is not
    configured or can't be read (the reel waits; nothing is guessed)."""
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
                "WHERE platform='facebook' AND status='published' "
                "AND published_at IS NOT NULL AND instr(first_comment_text, ?) > 0",
                (link,),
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
    return min(times) if times else None


def slot_hours(cadence):
    """Every brand shorts hour (all regions, sorted, once each) and the cadence's zone."""
    hours = sorted({t for region in cadence.regions.values() for t in region.shorts_times})
    if not hours:
        raise NoReelSlotError("the brand cadence (seo.cadence) names no shorts_times")
    return hours, cadence.tz


def next_slot(earliest: datetime, cadence) -> datetime:
    """The first shorts hour at or after ``earliest``, in UTC."""
    hours, tz = slot_hours(cadence)
    earliest = _aware(earliest)
    local = earliest.astimezone(tz)
    for offset in range(_SLOT_SEARCH_DAYS):
        day = local.date() + timedelta(days=offset)
        for hour in hours:
            slot = datetime.combine(day, hour, tzinfo=tz)
            if slot >= earliest:
                return slot.astimezone(timezone.utc)
    raise NoReelSlotError(f"no shorts slot within {_SLOT_SEARCH_DAYS} days of {earliest}")


def reel_slot(
    photo_live: datetime, now: datetime, cadence, requested: Optional[datetime] = None
) -> datetime:
    """The reel's post time: the first slot at or after photo post + gap, the
    request's own time and now, whichever is latest."""
    earliest = max(_aware(photo_live) + PHOTO_POST_GAP, _aware(now))
    if requested is not None:
        earliest = max(earliest, _aware(requested))
    return next_slot(earliest, cadence)


def default_cadence():
    """The brand cadence the long-forms book from (``seo_slots.waypost_cadence``)."""
    from ..pipeline.seo_slots import waypost_cadence

    return waypost_cadence(None)
