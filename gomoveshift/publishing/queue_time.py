"""Queue-time checks and slot alerts for every item the delivery queue holds.

The drain (``dispatch.drain_queue``) holds a row at its slot for reasons that were
already true when it was queued: a day reel nobody approved, a slot that is not a
readable time, a place label that may not publish, media whose privacy was never
attested. Found at the slot, each one is a missed post. :func:`check_item` runs the
same checks right after an item's rows are written, inside the same transaction, so

* a hand route (``enqueue-plan``, ``enqueue-asset``, ``queue add``, ``queue
  recover-terminal`` and its kin, a console one-off) refuses:
  :class:`QueueCheckRefusedError` rolls the rows back, and the message names the reason and the step that clears it;
* a pipeline route (``day-reels process``, the drive pipeline's auto-enqueue, the
  slot refill) keeps the rows and records an alert (:data:`QUEUED_UNAPPROVED` for an
  approval still to give, :data:`QUEUE_CHECK_FAILED` for anything else).

``--await-approval`` is the hand route's explicit "queue it and wait": an approval
still to give queues with a :data:`QUEUED_UNAPPROVED` alert; any other problem still
refuses. What can only be known at the slot (the journal day being public, the reel
already being live, the operator's hold, a paused platform) is not judged here; it
comes back as a note.

Alerts live in ``queue_alerts`` until the item is posted everywhere, discarded or
cancelled, or :data:`ALERT_TTL` old (:func:`alerts`).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from . import day_reel_gate

#: How long past its slot an item may still be on its way before it counts as missed.
SLOT_MISSED_GRACE = timedelta(minutes=5)
#: How long an alert is kept when its item never finishes.
ALERT_TTL = timedelta(days=7)

QUEUED_UNAPPROVED = "queued_unapproved"
SLOT_MISSED = "slot_missed"
QUEUE_CHECK_FAILED = "queue_check_failed"
ALERT_KINDS = (QUEUED_UNAPPROVED, SLOT_MISSED, QUEUE_CHECK_FAILED)

HAND = "hand"
PIPELINE = "pipeline"
ROUTES = (HAND, PIPELINE)

#: ``approval_source`` of an item that is not a day reel: it reached the queue only
#: through a publish plan whose review hash was confirmed (enqueue-plan / enqueue-asset).
PLAN_REVIEW = "plan_review"

_ENQUEUE_STEP = (
    "approve it on the day page, or pass --await-approval to queue it and wait for the approval"
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS queue_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    project_name TEXT NOT NULL,
    short_index INTEGER NOT NULL,
    platforms TEXT NOT NULL,
    day_link TEXT,
    slot_at TEXT,
    reason TEXT NOT NULL,
    cause TEXT,
    approval_source TEXT,
    at TEXT NOT NULL,
    pushed_at TEXT,
    UNIQUE (kind, project_name, short_index, slot_at)
);
"""


class QueueCheckRefusedError(ValueError):
    """A hand route's item failed its queue-time check; nothing was queued."""

    def __init__(self, project: str, short_index: int, problems: Sequence["Problem"], step: str):
        self.project = project
        self.short_index = short_index
        self.problems = tuple(problems)
        self.step = step
        why = "; ".join(p.reason for p in problems)
        super().__init__(
            f"refused to queue {project} short {short_index}, nothing queued: {why}"
            + (f". Next: {step}" if step else "")
        )


@dataclass(frozen=True)
class Problem:
    """One queue-time check that failed. ``code`` is ``day_reel_gate.OWNER_CODES``'s
    or ``slot``/``place_label``/``privacy``/``content``; ``approval`` marks one an
    owner's approval clears, ``pending`` one that can still clear before the slot
    without touching the queue (a privacy attestation the day's re-run writes)."""

    code: str
    reason: str

    @property
    def approval(self) -> bool:
        return self.code in day_reel_gate.APPROVAL_CODES

    @property
    def pending(self) -> bool:
        return self.code in _PENDING_CODES


#: Problems that may still clear before the slot without the queue changing: never a
#: refusal, always an alert, so the slot is not the first anyone hears of it.
_PENDING_CODES = ("privacy", "record")


@dataclass
class CheckOutcome:
    """What :func:`check_item` found: the problems, the alerts it recorded, the notes
    on what only the slot can tell, and the item's approval source."""

    project: str
    short_index: int
    problems: List[Problem] = field(default_factory=list)
    alerts: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    approval_source: Optional[str] = None


def ensure_schema(conn) -> None:
    """Every table the queue-time check writes, created OUTSIDE any enqueue
    transaction (``executescript`` commits)."""
    with conn:
        conn.executescript(SCHEMA)
    day_reel_gate.ensure_schema(conn)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _when(value: Any) -> datetime:
    moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError(f"{value!r} has no UTC offset")
    return moment


def _item_rows(conn, project: str, short_index: int) -> List[Dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM deliveries WHERE project_name=? AND short_index=? AND shadow=0 "
            "ORDER BY id",
            (project, short_index),
        )
    ]


def _open(rows: Iterable[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    from .queue import TERMINAL_STATUSES

    return [r for r in rows if r["status"] not in TERMINAL_STATUSES]


def _slot_of(rows: Iterable[Mapping[str, Any]]) -> Optional[str]:
    slots = sorted(s for s in (day_reel_gate.slot_iso(r["scheduled_at"]) for r in rows) if s)
    return slots[0] if slots else None


def _platforms(rows: Iterable[Mapping[str, Any]]) -> List[str]:
    return sorted({r["platform"] for r in rows})


def _day_link(project: str, rows: Sequence[Mapping[str, Any]]) -> Optional[str]:
    if not project.startswith(day_reel_gate.PROJECT_PREFIX) or not rows:
        return None
    try:
        return day_reel_gate.journal_link(rows[-1])
    except Exception:  # noqa: BLE001 -- an alert never fails on its link
        return None


def approval_of(conn, project: str) -> Optional[str]:
    """The item's approval on record: ``"day_page"`` for an approved day reel
    (``day_reel_gate.decision_source``), :data:`PLAN_REVIEW` for any other item, None
    for a day reel with no approval."""
    if not project.startswith(day_reel_gate.PROJECT_PREFIX):
        return PLAN_REVIEW
    try:
        return day_reel_gate.decision_source(conn, project)
    except sqlite3.OperationalError:  # no approvals table yet: nothing approved
        return None


def _privacy_problem(rows: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """The drain's privacy hold, read the way ``PrivacyAttestationLoader`` reads it:
    every attestation beside the row's sidecar, worst state wins."""
    from .dispatch import PRIVACY_ATTESTATION_GLOB, merge_privacy_attestations, privacy_hold_reason

    sidecars = sorted({str(r["sidecar_path"]) for r in rows if r.get("sidecar_path")})
    if not sidecars:
        return None  # a row from before sidecar paths: the drain resolves it its own way
    docs = []
    for path in sorted(Path(sidecars[-1]).parent.glob(PRIVACY_ATTESTATION_GLOB)):
        try:
            docs.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            return f"privacy attestation {path.name} unreadable: {exc}"
    return privacy_hold_reason(merge_privacy_attestations(docs))


def item_problems(conn, project: str, short_index: int, record: Any = None) -> List[Problem]:
    """Every fire-time hold that can be judged now, for one queued item: its slot is a
    readable UTC time, its place label may publish (``place_label_gate.
    place_label_problem``; the geocoded check needs the clip and stays at the slot), its
    media's privacy is attested ``verified``, and a day reel passes
    ``day_reel_gate.queue_time_problem``. Read-only; no commit."""
    rows = _item_rows(conn, project, short_index)
    live = _open(rows)
    problems: List[Problem] = []
    for row in live:
        try:
            _when(row["scheduled_at"])
        except (TypeError, ValueError) as exc:
            problems.append(
                Problem(
                    "slot",
                    f"{row['platform']} slot {row['scheduled_at']!r} is not a UTC time ({exc})",
                )
            )
    if record is not None:
        from .place_label_gate import place_label_problem

        label = place_label_problem(record)
        if label:
            problems.append(Problem("place_label", f"place label hold: {label}"))
    privacy = _privacy_problem(live)
    if privacy:
        problems.append(Problem("privacy", f"privacy hold: {privacy}"))
    if project.startswith(day_reel_gate.PROJECT_PREFIX):
        try:
            found = day_reel_gate.queue_time_problem(conn, project)
        except sqlite3.OperationalError as exc:
            found = ("not_approved", f"day reel {project}: no approval on record ({exc})")
        if found is not None:
            problems.append(Problem(*found))
    return problems


def slot_notes(project: str, rows: Sequence[Mapping[str, Any]], conn=None) -> List[str]:
    """What only the slot can tell, said once at queue time."""
    from ..operator_hold import publish_hold

    notes = []
    held = publish_hold(project)
    if held:
        notes.append(f"held now by the operator ({held}); it posts once that hold is lifted")
    if conn is not None:
        paused = {
            r[0]
            for r in conn.execute("SELECT platform FROM platform_pauses")
            if r[0] in _platforms(rows)
        }
        if paused:
            notes.append(f"{', '.join(sorted(paused))} paused now; it posts once resumed")
    if project.startswith(day_reel_gate.PROJECT_PREFIX):
        notes.append(
            "checked at the slot: its journal day is public, and it is not already live "
            "on each platform"
        )
    return notes


def _record_alert(
    conn,
    kind: str,
    project: str,
    short_index: int,
    rows: Sequence[Mapping[str, Any]],
    reason: str,
    *,
    now: str,
    cause: Optional[str] = None,
    slot_at: Optional[str] = None,
) -> Optional[int]:
    """One alert per kind, item and slot; None when it is already on record. No commit."""
    cur = conn.execute(
        "INSERT OR IGNORE INTO queue_alerts (kind, project_name, short_index, platforms, "
        "day_link, slot_at, reason, cause, approval_source, at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            kind,
            project,
            short_index,
            json.dumps(_platforms(rows)),
            _day_link(project, rows),
            slot_at if slot_at is not None else _slot_of(rows),
            reason,
            cause,
            approval_of(conn, project),
            now,
        ),
    )
    return int(cur.lastrowid) if cur.rowcount else None


def check_item(
    conn,
    project: str,
    short_index: int,
    *,
    route: str,
    record: Any = None,
    await_approval: bool = False,
    now: Optional[str] = None,
) -> CheckOutcome:
    """THE queue-time check, run by every route that writes a delivery row, right after
    the item's rows are written and INSIDE that transaction (no schema write, no commit:
    :func:`ensure_schema` first).

    Raises :class:`QueueCheckRefusedError` on a ``hand`` route with a problem (an approval
    still to give is let through with ``await_approval``), so the caller's rollback
    queues nothing; on a ``pipeline`` route records the alerts instead."""
    if route not in ROUTES:
        raise ValueError(f"route must be one of {ROUTES}, not {route!r}")
    now = now or _now()
    rows = _item_rows(conn, project, short_index)
    outcome = CheckOutcome(project, short_index)
    outcome.problems = item_problems(conn, project, short_index, record)
    outcome.notes = slot_notes(project, rows, conn)
    outcome.approval_source = approval_of(conn, project)
    if not outcome.problems:
        return outcome
    blocking = [p for p in outcome.problems if not p.pending]
    approval_only = all(p.approval for p in blocking)
    if route == HAND and blocking and not (await_approval and approval_only):
        step = (
            _ENQUEUE_STEP
            if approval_only
            else "fix the reason above and queue it again (nothing was written)"
        )
        raise QueueCheckRefusedError(project, short_index, blocking, step)
    for problem in outcome.problems:
        kind = QUEUED_UNAPPROVED if problem.approval else QUEUE_CHECK_FAILED
        if _record_alert(
            conn, kind, project, short_index, rows, problem.reason, now=now,
            cause="approval" if problem.approval else "pending" if problem.pending else "content",
        ) is not None:  # fmt: skip
            outcome.alerts.append(kind)
    return outcome


# --- the feed ----------------------------------------------------------------------


def _alert_row(conn, alert_id: int):
    return conn.execute("SELECT * FROM queue_alerts WHERE id=?", (alert_id,)).fetchone()


def _alert_dict(row: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "kind": row["kind"],
        "project": row["project_name"],
        "short_index": row["short_index"],
        "day_link": row["day_link"],
        "slot_at": row["slot_at"],
        "reason": row["reason"],
        "cause": row["cause"],
        "at": row["at"],
        "platforms": json.loads(row["platforms"] or "[]"),
        "approval_source": row["approval_source"],
        "id": row["id"],
    }


def _finished(conn, project: str, short_index: int) -> bool:
    rows = _item_rows(conn, project, short_index)
    if not rows:
        return True
    if project.startswith(day_reel_gate.PROJECT_PREFIX):
        decision = day_reel_gate._decision(conn, project)  # noqa: SLF001 -- same package
        if decision and decision["state"] == day_reel_gate.DISCARDED:
            return True
    statuses = {r["status"] for r in rows}
    return statuses <= {"published", "cancelled"} and (
        "published" in statuses or statuses == {"cancelled"}
    )


def alerts(
    conn,
    *,
    now: Optional[str] = None,
    kinds: Optional[Sequence[str]] = None,
    prefix: Optional[str] = None,
    prune: bool = True,
) -> List[Dict[str, Any]]:
    """The live alerts, newest first: an alert goes once its item is posted everywhere
    (or discarded / cancelled), or once it is :data:`ALERT_TTL` old. ``prune=False``
    filters the same way without deleting (a read-only database)."""
    moment = _when(now or _now())
    try:
        rows = conn.execute("SELECT * FROM queue_alerts ORDER BY at DESC, id DESC").fetchall()
    except sqlite3.OperationalError:
        return []
    keep, gone = [], []
    for row in rows:
        if _when(row["at"]) + ALERT_TTL <= moment or _finished(
            conn, row["project_name"], row["short_index"]
        ):
            gone.append(row["id"])
            continue
        if kinds and row["kind"] not in kinds:
            continue
        if prefix and not str(row["project_name"]).startswith(prefix):
            continue
        keep.append(_alert_dict(row))
    if prune and gone:
        with conn:
            conn.executemany("DELETE FROM queue_alerts WHERE id=?", [(i,) for i in gone])
    return keep


# --- the dry run ---------------------------------------------------------------------


def dry_run(conn, *, load_record: Optional[Callable[[str, int], Any]] = None):
    """Every queue-time check against every open item, read-only: ``[{project,
    short_index, platforms, slot_at, approval_source, verdict, problems, notes}]``,
    verdict ``ok``, ``ok_pending`` (only problems that may clear before the slot: an
    attestation still to verify, a record on a drive not mounted now),
    ``await_approval_only`` (a day reel whose approval is still to give) or
    ``refuse_on_hand_route``."""
    from .queue import TERMINAL_STATUSES

    placeholders = ",".join("?" for _ in TERMINAL_STATUSES)
    keys = [
        (r[0], r[1])
        for r in conn.execute(
            "SELECT DISTINCT project_name, short_index FROM deliveries WHERE shadow=0 "  # noqa: S608
            f"AND status NOT IN ({placeholders}) ORDER BY project_name, short_index",
            TERMINAL_STATUSES,
        )
    ]
    out = []
    for project, short_index in keys:
        rows = _open(_item_rows(conn, project, short_index))
        record = None
        problems: List[Problem] = []
        if load_record is not None:
            try:
                record = load_record(project, short_index)
            except Exception as exc:  # noqa: BLE001 -- reported, never fatal
                problems.append(Problem("record", f"its publish record cannot be read now: {exc}"))
        try:
            problems += item_problems(conn, project, short_index, record)
        except Exception as exc:  # noqa: BLE001 -- one bad item never stops the report
            problems.append(Problem("content", f"check failed: {exc}"))
        blocking = [p for p in problems if not p.pending]
        verdict = (
            "ok"
            if not problems
            else "ok_pending"
            if not blocking
            else (
                "await_approval_only"
                if all(p.approval for p in blocking)
                else "refuse_on_hand_route"
            )
        )
        out.append(
            {
                "project": project,
                "short_index": short_index,
                "platforms": _platforms(rows),
                "slot_at": _slot_of(rows),
                "approval_source": approval_of(conn, project),
                "verdict": verdict,
                "problems": [{"code": p.code, "reason": p.reason} for p in problems],
                "notes": slot_notes(project, rows, conn),
            }
        )
    return out
