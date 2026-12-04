"""Rule 18: every booked long-form slot ahead is really scheduled on YouTube.

Rule 2 counts any booking as filled. This rule asks YouTube about each one, with the
same test the upload's own read-back uses (``lf_schedule_guard``), so the two cannot
disagree on what "scheduled" means:

* a booked video whose slot is ahead but whose ``publishAt`` is missing or wrong is
  fixed in place (``update_privacy`` to private with the slot, read back) and noted;
* a booked video that is gone, rejected, failed processing, already public ahead of
  its slot, or will not take the slot, files one incident;
* a booked video YouTube has not finished processing ``PROCESSING_DUE_H`` before its
  slot files one incident;
* a booked video still not public ``PUBLIC_GRACE`` after its slot files one incident;
* a claim with no video yet, inside ``CLAIM_DUE_H`` of its slot, files one incident.

The upload step is the prevention; this is the backstop. It never deletes, uploads,
makes anything public or moves a video to another slot.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Tuple

from .store import new_incident, safe_name

logger = logging.getLogger(__name__)

KIND = "lf_slot_not_scheduled"
#: Booked slots this far ahead are checked (one ``videos.list`` per booked video).
HORIZON_DAYS = 28
#: A claim still without an upload this close to its slot will not make it on its own:
#: an LF needs a render and an upload, which take hours.
CLAIM_DUE_H = 72
#: YouTube flips a scheduled video public within minutes of its ``publishAt``.
PUBLIC_GRACE = timedelta(hours=1)
#: A booked video YouTube has not finished processing this close to its slot will most
#: likely miss it (Galley Head, 2026-12-02: two uploads sat "processing" for days).
PROCESSING_DUE_H = 72
#: Slots passed this long ago are no longer checked.
LOOKBACK = timedelta(hours=48)


def _aware(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _row(now_iso: str, b: Any, slot: datetime, why: str) -> Dict[str, Any]:
    tag = slot.astimezone(timezone.utc).strftime("%Y%m%dT%H%M")
    vid = b.video_id or "claim"
    return new_incident(
        KIND,
        f"{KIND}:{b.region}:{slot.isoformat()}:{vid}",
        f"lfsched_{safe_name(str(b.region))}_{tag}_{safe_name(vid)}.json",
        now_iso,
        region=b.region,
        slot=slot.isoformat(),
        project=b.project,
        video_id=b.video_id,
        why=why,
    )


def line(row: Dict[str, Any]) -> str:
    """The push text for one row."""
    what = f"video {row['video_id']}" if row.get("video_id") else "a claim with no upload"
    return (
        f"LF slot {row['slot']} ({row['region']}, {row.get('project') or 'unknown project'}): "
        f"{what} is not scheduled to go public then: {row['why']}."
    )


def slot_rows(
    bookings: Iterable[Any], yt: Any, now: datetime, now_iso: str, notes: List[str]
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """``(incident rows, notes of slots set in place)`` for the bookings in the window.

    A YouTube read that fails raises, so the caller reports the rule as not evaluated and
    no open row is closed on a guess."""
    # Lazy: ``drive_phases`` imports most of the pipeline, which imports ``health``.
    from ..pipeline.drive_phases import lf_schedule_guard as guard  # noqa: PLC0415

    now = _aware(now)
    rows: List[Dict[str, Any]] = []
    healed: List[str] = []
    seen = set()
    for b in sorted(bookings, key=lambda b: _aware(b.slot_at)):
        slot = _aware(b.slot_at)
        if not (now - LOOKBACK <= slot <= now + timedelta(days=HORIZON_DAYS)):
            continue
        if not b.video_id:
            if slot <= now + timedelta(hours=CLAIM_DUE_H):
                when = "has passed" if slot <= now else "is near"
                rows.append(_row(now_iso, b, slot, f"the slot {when} and nothing is uploaded"))
            continue
        if b.video_id in seen:
            continue
        seen.add(b.video_id)
        if slot > now:
            st = guard.read_state(yt, b.video_id)
            if guard.problem(st, slot) is not None:
                try:
                    guard.enforce_scheduled(
                        yt, video_id=b.video_id, want=slot, now=now,
                        project=b.project or None,
                    )  # fmt: skip
                except guard.LfScheduleHeldError as exc:  # left as it is: reported held
                    rows.append(_row(now_iso, b, slot, f"{exc.why}; held, not set: {exc.hold}"))
                    continue
                except guard.LfScheduleUnverifiedError as exc:
                    rows.append(_row(now_iso, b, slot, exc.why))
                    continue
                healed.append(f"rule 18 set {b.video_id} to go public at {slot.isoformat()}")
                logger.warning("LF-SLOT-HEALED video_id=%s slot=%s", b.video_id, slot.isoformat())
            processing = (st or {}).get("processing_status")
            left_h = (slot - now).total_seconds() / 3600
            if processing not in (None, "succeeded") and left_h <= PROCESSING_DUE_H:
                rows.append(
                    _row(
                        now_iso,
                        b,
                        slot,
                        f"YouTube is still {processing} it {left_h:.0f} h before its slot",
                    )
                )
        elif slot <= now - PUBLIC_GRACE:
            st = guard.read_state(yt, b.video_id)
            if st is not None and st.get("privacy") == "public":
                continue
            why = guard.unplayable(st) if st is not None else "YouTube no longer returns it"
            rows.append(
                _row(now_iso, b, slot, why or f"it is still {st.get('privacy')} after its slot")
            )
    notes.extend(healed)
    return rows, healed
