"""Put ONE cancelled, never-uploaded YouTube Short back in the queue at its own slot.

2026-12-01: seven Clonakilty Shorts were cancelled because nothing backed a place for
them; minutes later Joe gave the place ("County Cork": the morning started around
Clonakilty and the journal's Day 14 runs around Kinsale) and asked for them back in their
slots. ``cancelled`` is terminal and ``recover-terminal`` takes only ``failed_permanent`` /
``missing_remote`` rows, so there was no audited way back.

:func:`restore_cancelled` is that way, and only for this case. It refuses (writes nothing)
unless ALL hold: the row is ``cancelled`` on YouTube and not already recovered; it holds no
upload or post id (nothing ever reached YouTube); its own slot is at least
``YOUTUBE_MIN_LEAD`` away; no other live YouTube row is booked in the same UTC hour; and
its publish record reads and now passes the pre-upload place check the drain runs
(``place_label_gate.row_place_label_check``), so a Short is never restored still naming
only a country or a place its evidence does not back. The new row is inserted by ``queue.recover_terminal_delivery`` (linked by
``recovers_delivery_id``, the cancelled row untouched, an audit row in ``response_log``)
at the cancelled row's own ``scheduled_at``. Dry run unless ``apply``; never a YouTube call.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

from .queue import (
    TERMINAL_STATUSES,
    RecoveryRefusedError,
    check_recoverable,
    recover_terminal_delivery,
)

#: Mirrors ``cli/handlers/queue_reslot.YOUTUBE_MIN_LEAD``: a slot nearer than this is not
#: given out.
YOUTUBE_MIN_LEAD = timedelta(hours=1)
RESTORABLE_STATUSES = ("cancelled",)
ACTION = "restore_cancelled"


def _utc(stamp: str) -> datetime:
    dt = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def restore_cancelled(
    conn,
    delivery_id: int,
    authorized_by: str,
    *,
    record_loader: Callable[[str, int], Any],
    place_check: Callable[[Any], Optional[str]],
    now: Optional[datetime] = None,
    apply: bool = False,
) -> Dict[str, Any]:
    """Run every gate (see the module docstring); with ``apply`` insert the new row.
    Returns the evidence (with ``new_id`` once written); raises
    ``RecoveryRefusedError`` with nothing written on any refusal."""
    if not (authorized_by or "").strip():
        raise RecoveryRefusedError("--authorized-by must be a non-empty statement")
    now = now or datetime.now(timezone.utc)
    row = check_recoverable(conn, delivery_id, RESTORABLE_STATUSES)
    if row["platform"] != "youtube":
        raise RecoveryRefusedError(
            f"restore-cancelled takes YouTube rows only; delivery {delivery_id} is "
            f"{row['platform']!r}"
        )
    for col in ("platform_upload_id", "platform_post_id"):
        if (row[col] or "").strip():
            raise RecoveryRefusedError(
                f"delivery {delivery_id} holds {col}={row[col]!r}: it reached YouTube, so "
                "putting it back could upload it twice"
            )
    if not row["scheduled_at"]:
        raise RecoveryRefusedError(f"delivery {delivery_id} has no slot to restore")
    slot = _utc(row["scheduled_at"])
    if slot < now + YOUTUBE_MIN_LEAD:
        raise RecoveryRefusedError(
            f"delivery {delivery_id}'s slot {slot.isoformat()} is less than "
            f"{YOUTUBE_MIN_LEAD} away; reslot it instead"
        )
    hour = slot.replace(minute=0, second=0, microsecond=0)
    terminal = ", ".join("?" for _ in TERMINAL_STATUSES)
    for other in conn.execute(
        "SELECT id, scheduled_at FROM deliveries WHERE platform='youtube' AND shadow=0 "  # noqa: S608
        f"AND status NOT IN ({terminal}) AND id != ? AND scheduled_at IS NOT NULL",
        (*TERMINAL_STATUSES, delivery_id),
    ):
        try:
            other_slot = _utc(other["scheduled_at"])
        except ValueError:
            continue
        if other_slot.replace(minute=0, second=0, microsecond=0) == hour:
            raise RecoveryRefusedError(
                f"delivery {other['id']} already holds the YouTube hour {hour.isoformat()}"
            )
    try:
        record = record_loader(row["project_name"], row["short_index"])
    except Exception as exc:  # an unreadable plan is a refusal, never a guess
        raise RecoveryRefusedError(f"publish record unreadable: {exc}") from exc
    problem = place_check(row)
    if problem:
        raise RecoveryRefusedError(f"the Short would still be held before upload: {problem}")
    evidence: Dict[str, Any] = {
        "restored_from": "cancelled",
        "slot": slot.isoformat(),
        "title": getattr(getattr(record.payloads, "youtube", None), "title", None),
        "bracket_route": getattr(record, "bracket_route", None),
    }
    if not apply:
        return evidence
    evidence["new_id"] = recover_terminal_delivery(
        conn,
        delivery_id,
        authorized_by=authorized_by,
        evidence=evidence,
        now=now.isoformat(),
        scheduled_at=row["scheduled_at"],
        statuses=RESTORABLE_STATUSES,
        action=ACTION,
    )
    return evidence
