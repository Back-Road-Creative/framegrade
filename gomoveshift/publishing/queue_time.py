"""Queue-time checks and slot alerts for every item the delivery queue holds.

The drain (``dispatch.drain_queue``) holds a row at its slot for reasons that were
already true when it was queued: a day reel nobody approved, a slot that is not a
readable time, a place label that may not publish, media whose privacy was never
attested. Found at the slot, each one is a missed post. :func:`check_item` runs the
same checks right after an item's rows are written, inside the same transaction, so

* a hand route (``enqueue-plan``, ``enqueue-asset``, ``queue recover-terminal`` and
  its kin, a console one-off) refuses: :class:`QueueCheckRefusedError` rolls the rows
  back, and the message names the reason and the step that clears it;
* a pipeline route (``day-reels process``, the drive pipeline's auto-enqueue, the
  slot refill) keeps the rows and records an alert (:data:`QUEUED_UNAPPROVED` for an
  approval still to give, :data:`QUEUE_CHECK_FAILED` for anything else).

``--await-approval`` is the hand route's explicit "queue it and wait": an approval
still to give queues with a :data:`QUEUED_UNAPPROVED` alert; any other problem still
refuses. What can only be known at the slot (the journal day being public, the reel
already being live, the operator's hold, a paused platform) is not judged here; it
comes back as a note.

Missed slots (:func:`before_drain` / :func:`after_drain`): an item that has not gone
out :data:`SLOT_MISSED_GRACE` after its slot -- or that the drain holds at or after
its slot -- records one :data:`SLOT_MISSED` alert per item per slot with its cause,
pushed to the phone at once. An item whose approval is on record and whose cause is
not an approval or content problem (a transient platform error waiting out its
backoff, a drain that did not run) is retried through the ordinary drain in the same
pass, with no new approval; the drain's own gates (the day reel's, the already-live
look) still decide, so nothing unapproved posts and nothing posts twice.

Alerts live in ``queue_alerts`` until the item is posted everywhere, discarded or
cancelled, or :data:`ALERT_TTL` old (:func:`alerts`).
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import day_reel_gate
from .queue import is_auth_blocked, pause_for_auth

#: How long past its slot an item may still be on its way before it counts as missed.
#: THE grace: the missed-slot alarm and the late-release re-slot
#: (``day_reel_gate.reslot_late``) both read this one constant.
SLOT_MISSED_GRACE = timedelta(minutes=5)
#: How often the drain runs is read from its own recorded passes (:func:`drain_period`:
#: the longest of the recent gaps between passes), never assumed. This is the period
#: used only until two passes are on record. The first pass at or after a slot is the
#: item's first chance, on time however late after the slot it runs; an item with no
#: pass at all within the period plus :data:`SLOT_MISSED_GRACE` of its slot is late
#: (the drain did not run). See :func:`is_late`.
DRAIN_PERIOD = timedelta(hours=1)
#: The recent passes :func:`drain_period` reads, and the longest period it believes (a
#: longer gap is a drain that stopped, not its cadence).
DRAIN_PERIOD_PASSES = 6
DRAIN_PERIOD_MAX = timedelta(hours=6)
#: How long an alert is kept when its item never finishes.
ALERT_TTL = timedelta(days=7)

QUEUED_UNAPPROVED = "queued_unapproved"
SLOT_MISSED = "slot_missed"
QUEUE_CHECK_FAILED = "queue_check_failed"
#: A day reel's journal day was not public (or could not be read) when it was queued.
DAY_NOT_PUBLIC = "day_not_public"
#: The day's photo post time could not be read (spool or Meta): the reel's slot waits.
PHOTO_POST_UNKNOWN = "photo_post_unknown"
#: A day reel has no free brand slot to book (the cadence names none, or every slot in
#: the search window is taken): not a photo post problem, so its own kind.
NO_REEL_SLOT = "no_reel_slot"
#: A queued reel's photo post still is not live a day after it was queued.
PHOTO_POST_WAITING = "photo_post_waiting"
#: An approved item released after its slot plus the grace, moved to its next valid slot.
RESLOTTED_LATE = "reslotted_late"
#: A reel re-rendered after its approval: carried over (a re-encode) or to approve again.
RERENDERED = "rerendered_after_approval"
#: Queued or planned posts whose Instagram hashtags were cut to Instagram's cap before
#: posting (``instagram_hashtag_repair``): one summary alert per repair pass.
INSTAGRAM_TAGS_TRIMMED = "instagram_hashtags_trimmed"
#: Queued reels whose place-only lead was re-titled with the drive lead before posting, or
#: that stay held because it could not be (``lead_repair``): one summary alert per pass.
LEADS_RETITLED = "reel_leads_retitled"
#: A queued reel is over a chosen platform's length or size limit
#: (``platform_limits``): refused at enqueue, or held at ``needs_operator`` by a pass.
PLATFORM_LIMIT = "platform_limit"
ALERT_KINDS = (
    QUEUED_UNAPPROVED,
    SLOT_MISSED,
    QUEUE_CHECK_FAILED,
    DAY_NOT_PUBLIC,
    PHOTO_POST_UNKNOWN,
    NO_REEL_SLOT,
    PHOTO_POST_WAITING,
    RESLOTTED_LATE,
    RERENDERED,
    INSTAGRAM_TAGS_TRIMMED,
    LEADS_RETITLED,
    PLATFORM_LIMIT,
)
#: Kinds that summarise a pass rather than stand for one queued item: kept until
#: :data:`ALERT_TTL`, never dropped as their (absent) item "finished".
SUMMARY_KINDS = (INSTAGRAM_TAGS_TRIMMED, LEADS_RETITLED)
#: Kinds pushed to the phone the pass they are recorded. :data:`QUEUE_CHECK_FAILED` is one:
#: a queue-time problem that is not an approval (a bad slot, a place label, a privacy
#: attestation, a discarded reel) would otherwise be the slot's first anyone heard of it.
PUSH_KINDS = (
    QUEUE_CHECK_FAILED,
    SLOT_MISSED,
    PHOTO_POST_UNKNOWN,
    NO_REEL_SLOT,
    PHOTO_POST_WAITING,
    RERENDERED,
    INSTAGRAM_TAGS_TRIMMED,
    LEADS_RETITLED,
    PLATFORM_LIMIT,
)

#: Kinds not in :data:`PUSH_KINDS`, each with the push that reaches the phone instead: the
#: registry ``tests/test_no_lost_alerts.py`` walks, so a new kind must be pushed or say how.
PUSHED_ELSEWHERE = {
    QUEUED_UNAPPROVED: "the day reel's Approve nudge (day_reel_gate.nudges_to_push), "
    "first look and again two hours before the slot",
    DAY_NOT_PUBLIC: "pushed once the reel is approved (_pushes); until then the Approve "
    "nudge already says the reel waits",
    RESLOTTED_LATE: "the reel's hold push (day_reel_gate.note_hold)",
}

HAND = "hand"
PIPELINE = "pipeline"
ROUTES = (HAND, PIPELINE)

#: ``approval_source`` of an item that is not a day reel: it reached the queue only
#: through a publish plan whose review hash was confirmed (enqueue-plan / enqueue-asset).
PLAN_REVIEW = "plan_review"

#: Causes of a missed slot that a retry cannot fix: the owner or the content must change.
_NO_RETRY_CAUSES = ("approval", "content")

_ENQUEUE_STEP = (
    "approve it on the day page, or pass --approved-in-chat "
    f"'{day_reel_gate.CHAT_EVIDENCE_FORMAT}' with the owner's own message, "
    "or --await-approval to queue it and wait for the approval"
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
CREATE TABLE IF NOT EXISTS queue_drain_passes (
    at TEXT PRIMARY KEY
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


def alert_kind(problem: "Problem") -> str:
    """The alert a pipeline route records for a queue-time problem."""
    return QUEUED_UNAPPROVED if problem.approval else QUEUE_CHECK_FAILED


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
    #: Why a day reel's journal day was not public when it was queued, or None.
    day_not_public: Optional[str] = None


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
    """The item's approval on record: ``"day_page"``/``"chat"`` for an approved day reel
    (``day_reel_gate.decision_source``), :data:`PLAN_REVIEW` for any other item, None
    for a day reel with no approval."""
    if not project.startswith(day_reel_gate.PROJECT_PREFIX):
        return PLAN_REVIEW
    try:
        return day_reel_gate.decision_source(conn, project)
    except sqlite3.OperationalError:  # no approvals table yet: nothing approved
        return None


def _privacy_problem(rows: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """Always ``None``: blur disabled by owner 2026-12-05 (``dispatch.privacy_hold_reason``).
    A missing or unverified blur attestation no longer holds a queued item."""
    del rows
    return None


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
    try:
        from .day_reel_schedule import spacing_conflict

        crowded = spacing_conflict(conn, project, short_index)
    except sqlite3.Error:  # no deliveries table to compare: nothing queued
        crowded = None
    if crowded:
        problems.append(Problem("reel_spacing", crowded))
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


def site_day_public(link: str) -> bool:
    """Whether a day reel's journal day is public on the site now
    (``day_reels.journal_day_public``): what a hand route passes as ``day_public``."""
    from .day_reels import journal_day_public

    return journal_day_public(link)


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
    approved_in_chat: Optional[str] = None,
    day_not_public: Optional[str] = None,
    now: Optional[str] = None,
) -> CheckOutcome:
    """THE queue-time check, run by every route that writes a delivery row, right after
    the item's rows are written and INSIDE that transaction (no schema write, no commit:
    :func:`ensure_schema` first). ``approved_in_chat`` (``day_reel_gate.CHAT_EVIDENCE``)
    records the owner's chat approval of this exact render in the same transaction.

    Raises :class:`QueueCheckRefusedError` on a ``hand`` route with a problem (an approval
    still to give is let through with ``await_approval``), so the caller's rollback
    queues nothing; on a ``pipeline`` route records the alerts instead. ``day_not_public``
    (why a day reel's journal day is not public, read by the caller before its
    transaction) records a :data:`DAY_NOT_PUBLIC` alert at once on every route: the day
    can still go public before the slot, so it never refuses."""
    if route not in ROUTES:
        raise ValueError(f"route must be one of {ROUTES}, not {route!r}")
    now = now or _now()
    rows = _item_rows(conn, project, short_index)
    if approved_in_chat:
        if record is None:
            raise ValueError("a chat approval needs the record being queued")
        try:
            day_reel_gate.record_chat_approval(
                conn, project, media_sha256=str(record.media.sha256), evidence=approved_in_chat
            )  # fmt: skip
        except ValueError as exc:
            raise QueueCheckRefusedError(project, short_index, [Problem("approval", str(exc))], "")
    outcome = CheckOutcome(project, short_index)
    outcome.problems = item_problems(conn, project, short_index, record)
    outcome.notes = slot_notes(project, rows, conn)
    outcome.approval_source = approval_of(conn, project)
    if day_not_public and project.startswith(day_reel_gate.PROJECT_PREFIX):
        outcome.day_not_public = day_not_public
        if _record_alert(
            conn, DAY_NOT_PUBLIC, project, short_index, rows, day_not_public, now=now,
            cause="pending",
        ) is not None:  # fmt: skip
            outcome.alerts.append(DAY_NOT_PUBLIC)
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
        kind = alert_kind(problem)
        if _record_alert(
            conn, kind, project, short_index, rows, problem.reason, now=now,
            cause="approval" if problem.approval else "pending" if problem.pending else "content",
        ) is not None:  # fmt: skip
            outcome.alerts.append(kind)
    return outcome


# --- missed slots ----------------------------------------------------------------


@dataclass
class Overdue:
    """One item past its slot plus the grace, not out everywhere: its open rows, its
    cause (``approval``/``content``/``hold``/``error``/``lease``/``waiting``/``not_run``)
    and the reason in words. ``paused`` is a platform pause, with its recorded reason."""

    project: str
    short_index: int
    slot_at: str
    rows: List[Dict[str, Any]]
    cause: str
    reason: str
    approval_source: Optional[str]
    #: Set by :func:`before_drain` when it cleared this item's backoff for this pass.
    retried: bool = False

    @property
    def retryable(self) -> bool:
        return self.approval_source is not None and self.cause not in _NO_RETRY_CAUSES


def _reason_from_hold(text: str) -> str:
    return re.sub(r"^held:\s*", "", text)


def _is_hold(text: str) -> bool:
    """The drain's words for a hold (``held: ...``, ``operator hold: ...``, ``privacy hold:
    ...``, ``place label hold: ...``, ``validate hold: ...``), as against a failure."""
    return text.startswith("held") or re.search(r"\bhold\b", text, re.I) is not None


def _classify(conn, project: str, rows: Sequence[Mapping[str, Any]], now: datetime, seen):
    """``(cause, reason)`` for one late item: what this pass's drain said about its rows
    first (``seen``: delivery id -> the drain's own words), else what the queue shows."""
    from .dispatch import _PARKED_STATUSES, _WAITING_STATUSES

    if project.startswith(day_reel_gate.PROJECT_PREFIX):
        try:
            owner = day_reel_gate.owner_problem(conn, project)
        except Exception as exc:  # noqa: BLE001 -- unreadable is a content problem
            owner = ("content", str(exc))
        if owner is not None:
            code, reason = owner
            return ("approval" if code in day_reel_gate.OWNER_CODES else "content"), reason
    paused = _paused(conn)
    stopped = sorted({r["platform"] for r in rows if r["platform"] in paused})
    if stopped:
        return "paused", "; ".join(
            f"{p} is paused ({paused[p]}); it posts once {p} is resumed" for p in stopped
        )
    for row in rows:
        said = seen.get(row["id"])
        if said:
            lowered = said.lower()
            if "privacy" in lowered or "place label" in lowered or "near-identical" in lowered:
                return "content", _reason_from_hold(said)
            if _is_hold(said):
                return "hold", _reason_from_hold(said)
            return "error", said
    if project.startswith(day_reel_gate.PROJECT_PREFIX):
        held = conn.execute(
            "SELECT reason FROM day_reel_holds WHERE project_name=?", (project,)
        ).fetchone()
        if held:
            return "hold", held[0]
    for row in rows:
        if (
            row["lease_owner"]
            and row["lease_expires_at"]
            and row["lease_expires_at"] > now.isoformat()
        ):
            return "lease", (
                f"{row['platform']}#{row['id']} is leased by {row['lease_owner']} until "
                f"{row['lease_expires_at']}"
            )
    for row in rows:
        if row["status"] in _WAITING_STATUSES or row["status"] in _PARKED_STATUSES:
            return "waiting", f"{row['platform']}#{row['id']} is {row['status']}"
    for row in rows:
        if row["error_class"] and row["next_attempt_at"]:
            return "error", (
                f"{row['platform']}#{row['id']} failed ({row['error_class']}: "
                f"{row['error_detail'] or 'no detail'}); next try {row['next_attempt_at']}"
            )
    return "not_run", "no drain pass took it since its slot (the drain did not run, or was full)"


def record_pass(conn, now: str) -> None:
    """Note that a drain pass ran at ``now`` (:func:`before_drain` does, once per pass);
    passes older than :data:`ALERT_TTL` are forgotten."""
    ensure_schema(conn)
    with conn:
        conn.execute("INSERT OR IGNORE INTO queue_drain_passes (at) VALUES (?)", (now,))
        cutoff = (_when(now) - ALERT_TTL).isoformat()
        conn.execute("DELETE FROM queue_drain_passes WHERE at < ?", (cutoff,))


def _passes(conn) -> List[datetime]:
    try:
        return [_when(r[0]) for r in conn.execute("SELECT at FROM queue_drain_passes")]
    except sqlite3.OperationalError:  # no pass recorded yet
        return []


def drain_period(conn, now: Optional[str] = None) -> timedelta:
    """How often the drain actually runs: the longest gap between its last
    :data:`DRAIN_PERIOD_PASSES` recorded passes (before ``now``), so one slow pass never
    makes a slot look missed; :data:`DRAIN_PERIOD` until two passes are on record. A gap
    longer than :data:`DRAIN_PERIOD_MAX` is a stopped drain, not its cadence."""
    moment = _when(now) if now else None
    passes = sorted(p for p in _passes(conn) if moment is None or p <= moment)
    recent = passes[-DRAIN_PERIOD_PASSES:]
    gaps = [b - a for a, b in zip(recent, recent[1:]) if b - a <= DRAIN_PERIOD_MAX]
    return max(gaps) if gaps else DRAIN_PERIOD


def is_late(conn, slot_at: Any, now: str, *, this_pass: bool = False) -> bool:
    """Whether an item still not out at ``now`` has missed its ``slot_at``: the slot
    plus :data:`SLOT_MISSED_GRACE` has passed, and either a drain pass ran at or after
    the slot and did not send it, or no pass could have (``now`` is past the slot by
    :func:`drain_period` plus the grace: the drain did not run). The first pass at or
    after a slot is the item's first chance, so an hourly drain at :05 is on time.
    ``this_pass`` counts a pass at ``now`` itself (after the drain), else only passes
    before it (before the drain, or at the release)."""
    try:
        slot = _when(day_reel_gate.slot_iso(slot_at) or slot_at)
    except (TypeError, ValueError):
        return False  # an unreadable slot is held and journaled by the drain itself
    moment = _when(now)
    if moment - slot < SLOT_MISSED_GRACE:
        return False
    passes = _passes(conn)
    if any(slot <= p and (p < moment or (this_pass and p <= moment)) for p in passes):
        return True
    return moment - slot >= drain_period(conn, now) + SLOT_MISSED_GRACE


def console_missed_slot(conn, project: str, short_index: int, now: str) -> Optional[str]:
    """For the console's own missed-slot check (``console/notify.check_missed_slots``):
    the item's slot when the console is to push its missed slot, None when not. Exactly
    one push per missed slot: an item whose missed slot is already alerted
    (:data:`SLOT_MISSED`, by either) is never pushed again, and while the drain runs
    (a pass within :func:`drain_period` plus the grace) and has run since the slot, the
    dispatch pass alerts it (:func:`after_drain`). The console speaks for a drain that
    stopped or never ran since the slot."""
    ensure_schema(conn)
    slot = _slot_of(_open(_item_rows(conn, project, short_index)))
    if slot is None:
        return None
    if conn.execute(
        "SELECT 1 FROM queue_alerts WHERE kind=? AND project_name=? AND short_index=? "
        "AND slot_at=?",
        (SLOT_MISSED, project, short_index, slot),
    ).fetchone():
        return None
    moment, at = _when(now), _when(slot)
    passes = _passes(conn)
    running = any(moment - p <= drain_period(conn, now) + SLOT_MISSED_GRACE for p in passes)
    if running and any(p >= at for p in passes):
        return None
    return slot


def record_console_missed(
    conn, project: str, short_index: int, slot: str, reason: str, *, cause: str, now: str
) -> None:
    """The console pushed this item's missed slot: recorded as its :data:`SLOT_MISSED`
    alert, already pushed, so no dispatch pass pushes the same slot again."""
    alert = record_alert(
        conn, SLOT_MISSED, project, reason, cause=cause, now=now, short_index=short_index,
        slot_at=slot,
    )  # fmt: skip
    if alert is not None:
        mark_pushed(conn, alert["id"], now)


def _paused(conn) -> Dict[str, str]:
    """platform -> why it is paused (``platform_pauses``)."""
    try:
        rows = conn.execute("SELECT platform, reason FROM platform_pauses").fetchall()
    except sqlite3.OperationalError:  # a queue from before pause reasons were kept
        rows = [(r[0], None) for r in conn.execute("SELECT platform FROM platform_pauses")]
    return {r[0]: (r[1] or "no reason recorded") for r in rows}


def overdue(
    conn, now: str, *, seen: Optional[Mapping[int, str]] = None, this_pass: bool = False
) -> List[Overdue]:
    """Every item with an open row that missed its slot (:func:`is_late`; slots older
    than :data:`ALERT_TTL` are left alone), on every platform, a paused one included
    (its cause says the pause). A day reel still waiting for its photo post to set its
    slot has no slot to miss yet (:data:`PHOTO_POST_WAITING` covers it)."""
    from .queue import TERMINAL_STATUSES

    moment = _when(now)
    placeholders = ",".join("?" for _ in TERMINAL_STATUSES)
    rows = [
        dict(r)
        for r in conn.execute(
            f"SELECT * FROM deliveries WHERE shadow=0 AND status NOT IN ({placeholders}) "  # noqa: S608
            "AND scheduled_at IS NOT NULL ORDER BY id",
            TERMINAL_STATUSES,
        )
    ]
    items: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
    from .dispatch import _STATUS_AWAITING_MANUAL_PUBLISH

    for row in rows:
        if row["status"] == _STATUS_AWAITING_MANUAL_PUBLISH:
            continue  # a person posts it by design (TikTok inbox / Studio); told already
        items.setdefault((row["project_name"], row["short_index"]), []).append(row)
    out = []
    for (project, short_index), open_rows in items.items():
        slot = _slot_of(open_rows)
        if slot is None or moment - _when(slot) > ALERT_TTL:
            continue
        if not is_late(conn, slot, now, this_pass=this_pass):
            continue
        if project.startswith(day_reel_gate.PROJECT_PREFIX) and day_reel_gate.awaiting_photo_post(
            conn, project
        ):
            continue
        cause, reason = _classify(conn, project, open_rows, moment, seen or {})
        out.append(
            Overdue(
                project, short_index, slot, open_rows, cause, reason, approval_of(conn, project)
            )
        )
    return out


def before_drain(conn, now: str) -> List[Overdue]:
    """Before the drain: every late item, and for each one whose approval is on record
    and whose cause a retry can fix (an ordinary failure waiting out its backoff), its
    backoff cleared ONCE per slot -- before its slot-missed alert exists -- so this very
    pass sends it through the ordinary drain (its gates still decide). A platform
    throttle, a parked row and a row another worker holds a live lease on are never
    touched: those waits are the platform's or a person's, and an expired lease is the
    drain's own reconcile."""
    from .queue import NEXT_ATTEMPT_RETRY_BACKOFF

    ensure_schema(conn)
    late = overdue(conn, now)
    with conn:
        for item in late:
            if not item.retryable or item.cause != "error":
                continue
            if conn.execute(
                "SELECT 1 FROM queue_alerts WHERE kind=? AND project_name=? AND short_index=? "
                "AND slot_at=?",
                (SLOT_MISSED, item.project, item.short_index, item.slot_at),
            ).fetchone():
                continue  # retried once already for this slot; its backoff governs now
            for row in item.rows:
                cur = conn.execute(
                    "UPDATE deliveries SET next_attempt_at=NULL, updated_at=? "
                    "WHERE id=? AND status=? AND next_attempt_reason=? "
                    "AND (lease_expires_at IS NULL OR lease_expires_at<=?)",
                    (now, row["id"], row["status"], NEXT_ATTEMPT_RETRY_BACKOFF, now),
                )
                item.retried = item.retried or bool(cur.rowcount)
    record_pass(conn, now)
    return late


_ERROR_LINE = re.compile(r"^(?P<platform>[a-z]+)#(?P<id>[0-9]+): (?P<said>.*)$", re.S)


def drain_said(errors: Iterable[str]) -> Dict[int, str]:
    """delivery id -> what the drain's result said about it this pass."""
    said: Dict[int, str] = {}
    for line in errors:
        found = _ERROR_LINE.match(str(line))
        if found:
            said.setdefault(int(found["id"]), found["said"])
    return said


def after_drain(
    conn,
    now: str,
    *,
    before: Sequence[Overdue],
    errors: Iterable[str] = (),
    journal: Optional[Callable[[Dict[str, Any], str], None]] = None,
) -> List[Dict[str, Any]]:
    """After the drain: one :data:`SLOT_MISSED` alert per item per slot for every item
    that is still not out, that the drain held at or after its slot, or that went out
    only now on a retry (late is late). Returns the alerts recorded now; ``journal(row,
    text)`` writes each one down (an incident) as it is recorded."""
    ensure_schema(conn)
    moment = _when(now)
    said = drain_said(errors)
    recorded: List[Dict[str, Any]] = []
    candidates: Dict[Tuple[str, int], Tuple[str, str, Optional[str]]] = {}
    for item in overdue(conn, now, seen=said, this_pass=True):
        candidates[(item.project, item.short_index)] = (item.cause, item.reason, item.slot_at)
    # Held this pass at or after its slot: missed now, not in five minutes.
    for delivery_id, text in said.items():
        row = conn.execute("SELECT * FROM deliveries WHERE id=?", (delivery_id,)).fetchone()
        if row is None or not _is_hold(text):
            continue
        slot = day_reel_gate.slot_iso(row["scheduled_at"])
        if slot is None or _when(slot) > moment:
            continue
        key = (row["project_name"], row["short_index"])
        if key[0].startswith(day_reel_gate.PROJECT_PREFIX) and day_reel_gate.awaiting_photo_post(
            conn, key[0]
        ):
            continue  # its slot is not set yet: there is no slot to miss
        if key not in candidates:
            rows = _open(_item_rows(conn, *key))
            cause, reason = _classify(conn, key[0], rows, moment, said)
            candidates[key] = (cause, reason, _slot_of(rows) or slot)
    # Late before this pass (never merely due at it: :func:`is_late`), and out now.
    for item in before:
        key = (item.project, item.short_index)
        if key in candidates:
            continue
        rows = _item_rows(conn, *key)
        if rows and all(r["status"] in ("published", "cancelled") for r in rows):
            how = "retried" if item.retried else "sent"
            candidates[key] = (
                item.cause,
                f"{item.reason}; {how} at {now} and posted, late",
                item.slot_at,
            )
    with conn:
        for (project, short_index), (cause, reason, slot_at) in candidates.items():
            rows = _item_rows(conn, project, short_index)
            alert_id = _record_alert(
                conn, SLOT_MISSED, project, short_index, rows, reason,
                now=now, cause=cause, slot_at=slot_at,
            )  # fmt: skip
            if alert_id is not None:
                recorded.append(_alert_dict(_alert_row(conn, alert_id)))
    for alert in recorded:
        if journal is not None:
            rows = _item_rows(conn, alert["project"], alert["short_index"])
            if rows:
                text = (
                    f"{alert['project']} short {alert['short_index']} missed its "
                    f"{alert['slot_at']} slot ({alert['cause']}): {alert['reason']}"
                )
                journal(rows[0], text)
    return recorded


# --- day reels waiting for their photo post -------------------------------------------

#: How long a reel may wait for its day's photo post before :data:`PHOTO_POST_WAITING`.
PHOTO_POST_WAIT = timedelta(hours=24)


def book_day_reels(conn, now: str, find: day_reel_gate.BookingFinder) -> List[str]:
    """Book the slot of every day reel queued ahead of its day's photo post
    (``day_reel_gate.book_awaiting``). A photo post time that can't be read records a
    :data:`PHOTO_POST_UNKNOWN` alert (pushed at once; the reel keeps waiting, nothing is
    guessed); one still not live :data:`PHOTO_POST_WAIT` after the reel was queued
    records :data:`PHOTO_POST_WAITING`. Once booked, both go. Returns a line per reel
    that was booked or alerted."""
    ensure_schema(conn)
    lines: List[str] = []
    waiting = [
        r[0]
        for r in conn.execute(
            "SELECT project_name FROM day_reel_slot_basis WHERE basis=? ORDER BY project_name",
            (day_reel_gate.AWAITING_PHOTO_POST,),
        )
    ]
    for project in waiting:
        rows = _item_rows_of(conn, project)
        if not rows:
            continue
        index = rows[0]["short_index"]
        try:
            booked = day_reel_gate.book_awaiting(conn, project, now=now, find=find)
        except Exception as exc:  # noqa: BLE001 -- unknown is loud, never a guess
            from .day_reel_schedule import NoReelSlotError

            if isinstance(exc, NoReelSlotError):  # a slot problem, not a photo post one
                reason = no_reel_slot(conn, project, f"{exc}", now=now, short_index=index)
                if reason:
                    lines.append(reason)
                continue
            refused, paused = refused_token(exc), None
            if refused is not None:  # Meta refused its token: pause Facebook, as every pass
                paused = pause_for_auth(conn, "facebook", refused)
                conn.commit()
            reason = photo_post_unknown(
                conn, project, f"{exc}", now=now, short_index=index, paused=paused
            )
            if reason:
                lines.append(reason)
            continue
        if booked is not None:
            slot, label, note = booked
            with conn:
                conn.execute(
                    "DELETE FROM queue_alerts WHERE project_name=? AND kind IN (?, ?)",
                    (project, PHOTO_POST_UNKNOWN, PHOTO_POST_WAITING),
                )
            lines.append(f"{project} booked for {label} ({slot})" + (f"; {note}" if note else ""))
            continue
        since = day_reel_gate.awaiting_since(conn, project)
        if since and _when(now) - _when(since) >= PHOTO_POST_WAIT:
            reason = (
                f"day reel {project} was queued at {since} and its day's photo post is still "
                "not live, so its slot is not set (it posts about 3 h after the photo post)"
            )
            if record_alert(
                conn, PHOTO_POST_WAITING, project, reason, cause="photo_post", now=now,
                short_index=index,
            ):  # fmt: skip
                lines.append(reason)
    return lines


def refused_token(exc: Optional[BaseException]) -> Optional[BaseException]:
    """The platform's refused-access-token error in ``exc``'s chain
    (``queue.is_auth_blocked``), or None. A Meta read that the day reel's photo post
    time is wrapped in ``PhotoPostUnknownError``; the refusal is its cause."""
    for _ in range(6):
        if exc is None:
            return None
        if is_auth_blocked(exc):
            return exc
        exc = exc.__cause__ or exc.__context__
    return None


def photo_post_unknown(
    conn, project: str, why: str, *, now: str, short_index: int,
    paused: Optional[str] = None,
) -> Optional[str]:  # fmt: skip
    """Record that a day reel's photo post time can't be read (:data:`PHOTO_POST_UNKNOWN`,
    pushed at once; the reel's slot waits, nothing is guessed). ``paused`` is the
    refusal when the read failed because Meta refused its access token and the caller
    paused Facebook for it (``queue.pause_for_auth``, as every pass does); the alert
    then says so. Returns the reason when newly recorded."""
    if paused is not None:
        why = (
            "Meta refused its access token, so Facebook is paused until it is "
            f"re-authorized ({paused})"
        )
    reason = (
        f"day reel {project}: the day's photo post time can't be read ({why}); "
        "its slot waits, nothing is guessed"
    )
    cause = "auth_blocked" if paused is not None else "photo_post"
    if record_alert(
        conn, PHOTO_POST_UNKNOWN, project, reason, cause=cause, now=now, short_index=short_index
    ):
        return reason
    return None


def no_reel_slot(conn, project: str, why: str, *, now: str, short_index: int) -> Optional[str]:
    """Record that a day reel has no free brand slot to book (:data:`NO_REEL_SLOT`, pushed
    at once; the reel keeps waiting). Returns the reason when newly recorded."""
    reason = f"day reel {project}: no slot to post it at ({why}); it waits, nothing is guessed"
    if record_alert(
        conn, NO_REEL_SLOT, project, reason, cause="no_slot", now=now, short_index=short_index
    ):
        return reason
    return None


def clear_public_day_alerts(conn, day_public: Callable[[str], bool]) -> int:
    """Drop each :data:`DAY_NOT_PUBLIC` alert whose journal day is public now
    (``day_public(link)``, as :func:`site_day_public`): the day went public, so the
    alert is stale and must not be pushed after the Approve. A day that can't be read
    keeps its alert. Returns how many were cleared."""
    ensure_schema(conn)
    rows = conn.execute(
        "SELECT id, day_link FROM queue_alerts WHERE kind=? AND day_link IS NOT NULL",
        (DAY_NOT_PUBLIC,),
    ).fetchall()
    public: Dict[str, bool] = {}
    gone = []
    for row in rows:
        link = row["day_link"]
        if link not in public:
            try:
                public[link] = bool(day_public(link))
            except Exception:  # noqa: BLE001 -- unreadable is not public: the alert stays
                public[link] = False
        if public[link]:
            gone.append((row["id"],))
    if gone:
        with conn:
            conn.executemany("DELETE FROM queue_alerts WHERE id=?", gone)
    return len(gone)


def _item_rows_of(conn, project: str) -> List[Dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM deliveries WHERE project_name=? AND shadow=0 ORDER BY id", (project,)
        )
    ]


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
        if _when(row["at"]) + ALERT_TTL <= moment or (
            row["kind"] not in SUMMARY_KINDS
            and _finished(conn, row["project_name"], row["short_index"])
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


def _pushes(conn, row) -> bool:
    if row["kind"] in PUSH_KINDS:
        return True
    if row["kind"] != DAY_NOT_PUBLIC:
        return False
    # A day not public is the day page's to show while the reel waits for its approval
    # anyway; once the reel is approved, it is the one thing in the way: pushed. The
    # approval is read now, not only as it stood when the alert was recorded: a reel
    # queued ahead of its approval (day-reels process) is approved after its alert.
    source = row["approval_source"] or approval_of(conn, row["project_name"])
    return source in ("day_page", "chat")


def to_push(conn) -> List[Dict[str, Any]]:
    """Alerts the phone has not had (:data:`PUSH_KINDS`, and a day not public for an
    approved reel): each alert is its own push, never folded into an earlier push of
    the same hold reason."""
    ensure_schema(conn)
    return [
        _alert_dict(r)
        for r in conn.execute("SELECT * FROM queue_alerts WHERE pushed_at IS NULL ORDER BY id")
        if _pushes(conn, r)
    ]


def record_alert(
    conn,
    kind: str,
    project: str,
    reason: str,
    *,
    cause: str,
    now: str,
    short_index: int = 0,
    slot_at: Optional[str] = None,
    replace: bool = False,
) -> Optional[Dict[str, Any]]:
    """Record one alert outside an enqueue (its own transaction), once per kind, item
    and slot (``replace`` drops the item's earlier alerts of that kind first: each new
    event is its own alert). Returns it as :func:`alerts` shows it, or None when
    already on record."""
    if kind not in ALERT_KINDS:
        raise ValueError(f"unknown alert kind {kind!r}")
    ensure_schema(conn)
    with conn:
        if replace:
            conn.execute(
                "DELETE FROM queue_alerts WHERE kind=? AND project_name=? AND short_index=?",
                (kind, project, short_index),
            )
        rows = _item_rows(conn, project, short_index)
        alert_id = _record_alert(
            conn, kind, project, short_index, rows, reason, now=now, cause=cause,
            slot_at=slot_at if slot_at is not None else (_slot_of(rows) or ""),
        )  # fmt: skip
    return _alert_dict(_alert_row(conn, alert_id)) if alert_id is not None else None


def mark_pushed(conn, alert_id: int, now: Optional[str] = None) -> None:
    with conn:
        conn.execute(
            "UPDATE queue_alerts SET pushed_at=? WHERE id=? AND pushed_at IS NULL",
            (now or _now(), alert_id),
        )


def push_alerts(conn, send: Callable[[Dict[str, Any]], bool], now: Optional[str] = None) -> int:
    """Push every unpushed alert :func:`to_push` names through ``send(alert) -> delivered``; an
    alert that did not go out stays due for the next pass. Returns how many went out."""
    sent = 0
    for alert in to_push(conn):
        if send(alert):
            mark_pushed(conn, alert["id"], now)
            if alert["project"].startswith(day_reel_gate.PROJECT_PREFIX):
                # The reel's hold of this pass is what the alert said: one push per cause.
                day_reel_gate.mark_hold_said(conn, alert["project"])
            sent += 1
    return sent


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
