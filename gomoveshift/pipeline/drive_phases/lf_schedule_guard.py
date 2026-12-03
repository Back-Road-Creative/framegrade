"""A long-form upload counts as done only once YouTube shows it scheduled for its slot.

``videos.insert`` sends ``publishAt``, but nothing used to read it back: a slow
upload could overrun its slot, a video could come back without the time, or be
rejected, and the slot still counted as booked. ``enforce_scheduled`` runs right
after every long-form upload (regular LFs and superlong parts) and before the
booking:

* the slot has passed and the video is not public (a slow upload overran it, or it
  never went out) -> a fresh slot from ``resolve(now)``; a video that already went
  public at its slot is left alone;
* YouTube shows another time, or none -> the slot is set with ``update_privacy``
  and read back again;
* the video is gone, rejected, failed, or already public -> ``LfScheduleUnverifiedError``
  and the slot is not booked.

The same check is the hourly backstop's per-video test (``health.lf_schedule``),
so the upload and the backstop cannot disagree on what "scheduled" means.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Callable, Optional

logger = logging.getLogger("gomoveshift.pipeline.drive_phases.phase_d")

# ``status.uploadStatus`` values that mean the video will never play.
BAD_UPLOAD_STATUSES = frozenset({"rejected", "failed", "deleted"})
# YouTube stores ``publishAt`` to the second; anything closer counts as the slot.
SLOT_TOLERANCE_SECONDS = 1


class LfScheduleUnverifiedError(RuntimeError):
    """The upload exists but YouTube does not show it scheduled for a future slot."""

    def __init__(self, video_id: str, why: str):
        self.video_id = video_id
        self.why = why
        super().__init__(
            f"LF_SCHEDULE_UNVERIFIED video_id={video_id}: {why}. The upload does not count as "
            "done and its slot is not booked; the hourly health check reports it until fixed."
        )


def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def same_slot(a: Optional[datetime], b: Optional[datetime]) -> bool:
    """True when two publish times name the same slot."""
    if a is None or b is None:
        return False
    return abs((_aware(a) - _aware(b)).total_seconds()) <= SLOT_TOLERANCE_SECONDS


def read_state(yt, video_id: str) -> Optional[dict]:
    """The live state of one video through the uploader (``video_upload_state``), falling
    back to ``video_schedule`` for an uploader without it (no processing fields)."""
    reader = getattr(yt, "video_upload_state", None)
    if callable(reader):
        return reader(video_id)
    return yt.video_schedule(video_id)


def unplayable(st: dict) -> Optional[str]:
    """Why a video with live state ``st`` will never go public on its own, else ``None``."""
    upload = st.get("upload_status")
    if upload in BAD_UPLOAD_STATUSES:
        reason = st.get("rejection_reason") or st.get("failure_reason")
        return f"YouTube upload status is {upload}" + (f" ({reason})" if reason else "")
    if st.get("processing_status") in ("failed", "terminated"):
        return f"YouTube processing {st.get('processing_status')}"
    return None


def problem(st: Optional[dict], want: datetime) -> Optional[str]:
    """Why ``st`` is not "private, scheduled for ``want``", else ``None``."""
    if st is None:
        return "YouTube no longer returns the video"
    bad = unplayable(st)
    if bad:
        return bad
    if st.get("privacy") == "public":
        return "the video is already public, not scheduled"
    if st.get("privacy") != "private":
        return f"privacy is {st.get('privacy')!r}, not private"
    if not same_slot(st.get("publish_at"), want):
        got = st.get("publish_at")
        return (
            f"publishAt is {got.isoformat() if got else 'not set'}, not {_aware(want).isoformat()}"
        )
    return None


def enforce_scheduled(
    yt,
    *,
    video_id: str,
    want: datetime,
    now: datetime,
    resolve: Optional[Callable[[datetime], Optional[datetime]]] = None,
) -> datetime:
    """Make ``video_id`` private and scheduled for ``want`` (or a fresh slot when ``want``
    has passed), confirm it on read-back, and return the verified slot.

    Raises ``LfScheduleUnverifiedError`` when that cannot be done. Never deletes, re-uploads or
    makes anything public: the only write is ``update_privacy`` to private with the slot.
    """
    want, now = _aware(want), _aware(now)
    st = read_state(yt, video_id)
    if st is None or unplayable(st):
        raise LfScheduleUnverifiedError(video_id, problem(st, want) or "unknown state")
    if want <= now:
        if st.get("privacy") == "public":
            return want  # it went public at its slot: nothing left to schedule
        fresh = resolve(now) if resolve is not None else None
        if fresh is None or _aware(fresh) <= now:
            raise LfScheduleUnverifiedError(
                video_id,
                f"its slot {want.isoformat()} has passed, it is not public, and no later free "
                "slot was found",
            )
        logger.warning(
            "LF-SLOT-OVERRUN video_id=%s: slot %s passed before it went public; moving to %s",
            video_id,
            want.isoformat(),
            _aware(fresh).isoformat(),
        )
        want = _aware(fresh)
    why = problem(st, want)
    if why is None:
        return want
    if st.get("privacy") == "public":
        raise LfScheduleUnverifiedError(video_id, why)
    logger.warning("LF-SCHEDULE-SET video_id=%s: %s; setting it", video_id, why)
    yt.update_privacy(video_id, privacy="private", publish_at=want)
    why = problem(read_state(yt, video_id), want)
    if why is not None:
        raise LfScheduleUnverifiedError(video_id, f"after setting the slot, {why}")
    return want


def verify_record(yt, record: dict, *, now: datetime, resolve=None) -> dict:
    """``enforce_scheduled`` over an upload record (``video_id``, ISO ``publish_at``). The
    verified slot is written back into ``record["publish_at"]`` (it may have moved) with
    ``schedule_verified_at``. A record without a slot is returned unchanged."""
    vid, raw = record.get("video_id"), record.get("publish_at")
    if not (vid and raw):
        return record
    want = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    slot = enforce_scheduled(yt, video_id=vid, want=want, now=now, resolve=resolve)
    if not same_slot(slot, want):
        record["publish_at"] = slot.isoformat()
    record["schedule_verified_at"] = _aware(now).isoformat()
    return record
