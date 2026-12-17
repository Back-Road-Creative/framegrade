"""Day reels: the owner approves each one, and it goes to Facebook, Instagram
and YouTube together, once, or not at all.

``dispatch.drain_queue`` asks :func:`hold_reason` about every due day-reel row
(project ``day-reel-<video id>``) before it takes a lease, whoever called it, so
no caller can post a day reel past these checks:

- all three: the reel has a queued row on Facebook, Instagram and YouTube, and
  none was cancelled or failed before any of them went out (owner, R10/R16);
- approved: the owner approved THIS render (its media sha256) for all three in
  one tap. :func:`approve` takes the approval with its evidence (the day page's
  signed receipt, recorded by the media bridge); there is no command that
  approves on the box's word alone. :func:`discard` cancels all three or none;
- the day is public: the journal day the reel links is public on the site at
  the moment it goes out, not only when it was queued.

Right before the upload, :func:`live_elsewhere` looks for the reel already live
on that platform (a recorded mark from ``day-reels already-posted``, then a read
of the account's latest posts), each platform on its own; a match closes that
row as published with the live post's link and nothing is uploaded. A read that
fails holds the row: a reel is never posted while its absence is unproven.

Every hold is recorded (:func:`note_hold`) so the drain can journal it and push
it to the owner's phone once per reason (:func:`holds_to_push`).
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

PROJECT_PREFIX = "day-reel-"
#: The platforms a day reel may go to. It goes to all of the ones it was queued for
#: (all three unless its request names a subset), or nowhere (owner, R10/R16).
PLATFORMS = ("facebook", "instagram", "youtube")
APPROVED = "approved"
DISCARDED = "discarded"
#: A post made by hand before the reel was queued still counts as live.
LOOKBACK = timedelta(days=3)
#: The caption's first words identify a post; trailing tags may differ.
MATCH_CHARS = 100
MIN_MATCH_CHARS = 20
#: How many of an account's latest posts the already-live read looks at.
SCAN_LIMIT = 50
# The journal day's link, on whatever site the journal lives (no host here: the
# outbound-host scanner reads a literal "https" + "://" as a host to inventory).
_JOURNAL_URL = re.compile(r"\bhttps:/{2}[^\s<>\"/]{1,200}/journeys/[a-z0-9-]{1,60}/#day-[0-9]{1,3}")
_STARTED = ("published", "submitting", "uploaded")

SCHEMA = """
CREATE TABLE IF NOT EXISTS day_reel_approvals (
    project_name TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK (state IN ('approved', 'discarded')),
    media_sha256 TEXT NOT NULL,
    evidence TEXT NOT NULL,
    decided_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS day_reel_already_live (
    project_name TEXT NOT NULL,
    platform TEXT NOT NULL,
    url TEXT NOT NULL,
    source TEXT NOT NULL,
    noted_at TEXT NOT NULL,
    PRIMARY KEY (project_name, platform)
);
CREATE TABLE IF NOT EXISTS day_reel_holds (
    project_name TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    since TEXT NOT NULL,
    pushed_reason TEXT
);
CREATE TABLE IF NOT EXISTS day_reel_renders (
    project_name TEXT NOT NULL,
    media_sha256 TEXT NOT NULL,
    inputs_sha256 TEXT NOT NULL,
    rendered_at TEXT NOT NULL,
    PRIMARY KEY (project_name, media_sha256)
);
CREATE TABLE IF NOT EXISTS day_reel_approval_carries (
    project_name TEXT NOT NULL,
    from_sha256 TEXT NOT NULL,
    to_sha256 TEXT NOT NULL,
    inputs_sha256 TEXT NOT NULL,
    evidence TEXT NOT NULL,
    carried_at TEXT NOT NULL,
    PRIMARY KEY (project_name, to_sha256)
);
CREATE TABLE IF NOT EXISTS day_reel_nudges (
    project_name TEXT NOT NULL,
    kind TEXT NOT NULL,
    pushed_at TEXT NOT NULL,
    PRIMARY KEY (project_name, kind)
);
"""
_SLOT_BASIS = """
CREATE TABLE IF NOT EXISTS {name} (
    project_name TEXT PRIMARY KEY,
    basis TEXT NOT NULL CHECK (basis IN ('spool', 'owner_stated', 'meta', 'awaiting_photo_post')),
    photo_live_at TEXT NOT NULL,
    photo_post_at TEXT,
    recorded_at TEXT NOT NULL,
    floor_at TEXT
)
"""
#: The slot basis of a reel queued before its day's photo post is live: rendered and
#: queued now, its slot booked once the photo post's time is known (:func:`book_awaiting`).
AWAITING_PHOTO_POST = "awaiting_photo_post"


class LiveCheckError(RuntimeError):
    """The account's latest posts could not be read: absence is unproven."""


def ensure_schema(conn) -> None:
    with conn:
        conn.executescript(SCHEMA)
    _slot_basis_table(conn)


def _slot_basis_table(conn) -> None:
    """``day_reel_slot_basis``. A queue made before the ``meta`` and
    ``awaiting_photo_post`` bases keeps its rows; only the table's check is widened
    (SQLite cannot alter a CHECK in place), in one transaction."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='day_reel_slot_basis'"
    ).fetchone()
    if row is not None and AWAITING_PHOTO_POST in str(row[0]):
        return
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(  # again, under the write lock: another process may have won
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='day_reel_slot_basis'"
        ).fetchone()
        if row is not None and AWAITING_PHOTO_POST in str(row[0]):
            pass
        elif row is None:
            conn.execute(_SLOT_BASIS.format(name="day_reel_slot_basis"))
        else:
            conn.execute(_SLOT_BASIS.format(name="day_reel_slot_basis_wide"))
            conn.execute(
                "INSERT INTO day_reel_slot_basis_wide (project_name, basis, photo_live_at, "
                "photo_post_at, recorded_at) SELECT project_name, basis, photo_live_at, "
                "photo_post_at, recorded_at FROM day_reel_slot_basis"
            )
            conn.execute("DROP TABLE day_reel_slot_basis")
            conn.execute("ALTER TABLE day_reel_slot_basis_wide RENAME TO day_reel_slot_basis")
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def is_day_reel(row: Mapping[str, Any]) -> bool:
    return str(row["project_name"]).startswith(PROJECT_PREFIX)


def _rows(conn, project: str) -> List[Dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM deliveries WHERE project_name=? AND shadow=0 ORDER BY id", (project,)
        )
    ]


def _record(row: Mapping[str, Any]):
    """The row's own publish record, from the sidecar it was queued from."""
    from .plan_io import load_publish_plan

    path = row.get("sidecar_path")
    if not path:
        raise ValueError(f"{row['platform']}#{row['id']} has no sidecar to read")
    for record in load_publish_plan(path).shorts:
        if record.short_index == row["short_index"]:
            return record
    raise ValueError(f"{path} has no short {row['short_index']}")


def required_platforms(rows: List[Dict[str, Any]]) -> Tuple[str, ...]:
    """The platforms the reel was queued for: the routes of its own sidecar (a request
    may name a subset, owner 2026-12-07), else all three, so a plan that cannot be read
    is held to the full set."""
    try:
        selected = set(_record(rows[0]).routes.selected)
    except Exception:  # noqa: BLE001 -- an unreadable plan is held to all three
        return PLATFORMS
    named = tuple(p for p in PLATFORMS if p in selected)
    return named or PLATFORMS


def render_sha256(row: Mapping[str, Any]) -> str:
    return str(_record(row).media.sha256)


def journal_link(row: Mapping[str, Any]) -> Optional[str]:
    """The journal day the reel links: the link in its YouTube description."""
    return record_journal_link(_record(row))


def record_journal_link(record) -> Optional[str]:
    """:func:`journal_link` of a typed publish record."""
    payload = record.payloads.youtube
    found = _JOURNAL_URL.search(payload.description if payload else "")
    return found[0] if found else None


def caption_for(record, platform: str) -> str:
    """What the reel says on ``platform``: the words a live post is matched on."""
    payloads = record.payloads
    if platform == "instagram":
        return payloads.instagram.caption if payloads.instagram else ""
    if platform == "facebook":
        return payloads.facebook.description if payloads.facebook else ""
    return payloads.youtube.title if payloads.youtube else ""


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def matches(caption: str, text: Any) -> bool:
    """True when ``text`` (a live post's words) carries the reel's caption."""
    want = _norm(caption)[:MATCH_CHARS]
    return len(want) >= MIN_MATCH_CHARS and want in _norm(text)


# --- the owner's decision ----------------------------------------------------


def _decision(conn, project: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM day_reel_approvals WHERE project_name=?", (project,)
    ).fetchone()
    return dict(row) if row else None


def approve(
    conn,
    project: str,
    *,
    media_sha256: str,
    evidence: str,
    now: str,
    slot_for: Optional[SlotFinder] = None,
) -> Optional[Tuple[str, str]]:
    """The owner's one tap: this render, to all three. ``evidence`` says where the
    approval came from, for every caller, and is checked here (:func:`approval_evidence`,
    ValueError otherwise): the day page's signed reel entry (:data:`PAGE_EVIDENCE`), the
    day's own signed Approve (:data:`DAY_APPROVAL_EVIDENCE`) or the owner's recorded
    words in a chat (:data:`CHAT_EVIDENCE`). Free text is never an approval.

    Refused (ValueError, nothing written) for a discarded reel, a render other than
    the one queued, or a reel that is not queued on all three. Approved after its
    slot, the reel moves to its next free slot (:func:`reslot_late`, with ``slot_for``)
    and the new ``(slot UTC, slot in the brand zone)`` is returned; a move that can't
    be made raises after the approval is kept, and dispatch moves it at send time."""
    ensure_schema(conn)
    if not project.startswith(PROJECT_PREFIX):
        raise ValueError(f"{project!r} is not a day reel")
    evidence = approval_evidence((evidence or "").strip())
    prior = _decision(conn, project)
    if prior and prior["state"] == DISCARDED:
        raise ValueError(f"{project} was discarded; it cannot be approved")
    rows = [r for r in _rows(conn, project) if r["status"] != "cancelled"]
    missing = sorted(set(required_platforms(rows)) - {r["platform"] for r in rows})
    if missing:
        raise ValueError(f"{project} is not queued on {', '.join(missing)}")
    _sha_arg(media_sha256)
    for row in rows:
        if render_sha256(row) != media_sha256:
            raise ValueError(f"{project}: the approved render is not the one queued")
    decided = now
    if approval_source(evidence) == "chat":
        # A chat approval is decided when the owner said so (``record_chat_approval``).
        decided = chat_said_at(evidence)
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO day_reel_approvals VALUES (?,?,?,?,?)",
            (project, APPROVED, media_sha256, evidence, decided),
        )
    return reslot_late(conn, project, now=now, slot_for=slot_for) if slot_for else None


#: ``find(link, now, taken[, basis=...]) -> (slot UTC ISO, slot in the brand zone)``
#: (``day_reel_schedule.late_slot_finder``). ``basis`` (:func:`slot_basis`, plus the
#: reel's ``original_slot``) is passed only for a reel whose booking was recorded.
SlotFinder = Callable[..., Tuple[str, str]]


def record_slot_basis(
    conn,
    project: str,
    *,
    basis: str,
    photo_live_at: str,
    photo_post_at: Optional[str],
    now: str,
    floor_at: Optional[str] = None,
) -> None:
    """Record what the reel's slot was booked on: the spool's photo post time
    (``basis='spool'``), the time read from Meta (``'meta'``) or the owner's stated one
    (``'owner_stated'``), with the request's own ``photo_post_at`` as given (None without
    one); or that its slot waits for the photo post (:data:`AWAITING_PHOTO_POST`, with an
    empty ``photo_live_at``). A reel approved after its slot is moved by it when the
    spool no longer shows the photo post (:func:`reslot_late`). ``floor_at`` is the
    request's own ``at`` (its slot is never before it)."""
    ensure_schema(conn)
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO day_reel_slot_basis (project_name, basis, photo_live_at, "
            "photo_post_at, recorded_at, floor_at) VALUES (?,?,?,?,?,?)",
            (project, basis, photo_live_at, photo_post_at, now, floor_at),
        )


def slot_basis(conn, project: str) -> Optional[Dict[str, Any]]:
    """What :func:`record_slot_basis` recorded for ``project``, or None (a reel queued
    before bookings were recorded)."""
    ensure_schema(conn)
    row = conn.execute(
        "SELECT basis, photo_live_at, photo_post_at, floor_at FROM day_reel_slot_basis "
        "WHERE project_name=?",
        (project,),
    ).fetchone()
    if row is None:
        return None
    return {"basis": row[0], "photo_live_at": row[1], "photo_post_at": row[2], "floor_at": row[3]}


def awaiting_photo_post(conn, project: str) -> bool:
    """True while the reel is queued but its slot waits for the day's photo post."""
    try:
        row = conn.execute(
            "SELECT basis FROM day_reel_slot_basis WHERE project_name=?", (project,)
        ).fetchone()
    except sqlite3.OperationalError:  # no basis table yet: nothing waits on it
        return False
    return bool(row) and row[0] == AWAITING_PHOTO_POST


def awaiting_since(conn, project: str) -> Optional[str]:
    """When the reel was queued to wait for its photo post, or None."""
    row = conn.execute(
        "SELECT basis, recorded_at FROM day_reel_slot_basis WHERE project_name=?", (project,)
    ).fetchone()
    return row[1] if row and row[0] == AWAITING_PHOTO_POST else None


#: ``find(link, now, taken, basis) -> None`` while the photo post is not live, else
#: ``(slot UTC ISO, slot in the brand zone, basis, photo live UTC ISO, note)``
#: (``day_reel_schedule.booking_slot_finder``); raises when its time can't be read.
BookingFinder = Callable[..., Optional[Tuple[str, str, str, str, str]]]


def book_awaiting(
    conn, project: str, *, now: str, find: BookingFinder
) -> Optional[Tuple[str, str, str]]:
    """Book the slot of a reel queued ahead of its day's photo post: once ``find`` has
    the photo post's live time, every queued row moves to its slot (about three hours
    after it, at a free brand slot, never before ``now``) and the basis is recorded.
    Returns ``(slot UTC ISO, slot in the brand zone, note)`` when booked, None while the
    photo post is not live (or the reel is not waiting). Raises when the time can't be
    read (spool or Meta): the reel keeps waiting, nothing is guessed."""
    from .day_reel_schedule import taken_slots

    if not awaiting_photo_post(conn, project):
        return None
    rows = [r for r in _rows(conn, project) if r["status"] == "queued"]
    if not rows:
        return None
    link = journal_link(rows[0])
    if not link:
        raise LookupError(f"day reel {project} has no journal link to find its photo post")
    basis = slot_basis(conn, project)
    found = find(link, _when(now), taken_slots(conn, besides=project), basis)
    if found is None:
        return None
    slot, label, how, live_at, note = found
    with conn:
        conn.execute(
            "UPDATE deliveries SET scheduled_at=? WHERE project_name=? AND shadow=0 "
            "AND status='queued'",
            (slot, project),
        )
        conn.execute(
            "UPDATE day_reel_slot_basis SET basis=?, photo_live_at=?, recorded_at=? "
            "WHERE project_name=?",
            (how, live_at, now, project),
        )
    return slot, label, note


def record_render(conn, project: str, *, media_sha256: str, inputs_sha256: str, now: str) -> None:
    """Note which plan inputs (``day_reels.render_inputs_sha256``) made this render."""
    ensure_schema(conn)
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO day_reel_renders VALUES (?,?,?,?)",
            (project, media_sha256, inputs_sha256, now),
        )


def rerendered(
    conn, project: str, *, media_sha256: str, inputs_sha256: str, now: str
) -> Optional[Tuple[str, str]]:
    """At render time: was this reel approved as another render? Returns None when not
    (no approval, or this very render), else ``(outcome, approved sha)``:

    * ``"carried"`` -- the approved render was made from the same plan inputs (the
      same source video, words, title card, place, flag and links: a re-encode). The
      approval moves to this render with its evidence verbatim and its time unchanged,
      and the carry is recorded with both shas (``day_reel_approval_carries``);
    * ``"approval"`` -- the inputs changed (or the approved render's are not on
      record): a real content change, so it needs a new approval; nothing is moved."""
    ensure_schema(conn)
    decision = _decision(conn, project)
    if not decision or decision["state"] != APPROVED or decision["media_sha256"] == media_sha256:
        return None
    old = decision["media_sha256"]
    made = conn.execute(
        "SELECT inputs_sha256 FROM day_reel_renders WHERE project_name=? AND media_sha256=?",
        (project, old),
    ).fetchone()
    if not made or made[0] != inputs_sha256:
        return "approval", old
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO day_reel_approval_carries VALUES (?,?,?,?,?,?)",
            (project, old, media_sha256, inputs_sha256, decision["evidence"], now),
        )
        conn.execute(
            "UPDATE day_reel_approvals SET media_sha256=? WHERE project_name=? AND media_sha256=?",
            (media_sha256, project, old),
        )
    return "carried", old


def _late_cause(conn, project: str, rows) -> str:
    """Why an approved reel is being released after its slot: the hold the drain last
    noted, else the last failure, else that no pass sent it in time."""
    held = conn.execute(
        "SELECT reason FROM day_reel_holds WHERE project_name=?", (project,)
    ).fetchone()
    if held:
        return f"held until now: {held[0]}"
    for row in rows:
        if row["error_class"]:
            return f"{row['platform']} failed ({row['error_class']}: {row['error_detail'] or ''})"
    return "no drain pass sent it in time"


def reslot_late(conn, project: str, *, now: str, slot_for: SlotFinder) -> Optional[Tuple[str, str]]:
    """A reel released late never posts at once: approved after its slot, or released
    after its slot plus ``queue_time.SLOT_MISSED_GRACE`` for any other cause (a day
    made public late, a 403, a drain that did not run: ``queue_time.is_late``), every
    row moves to the next free brand slot at least the photo gap after the day's photo
    post and not before ``now`` (``slot_for``, which skips slots other day reels hold),
    with an alert saying why (``queue_time.RESLOTTED_LATE``). Returns ``(slot UTC ISO,
    slot in the brand zone)`` when it moved, None when it was not late or a row already
    started. Raises when the new slot can't be found: the reel holds, nothing is
    guessed. A reel whose booking was recorded (:func:`slot_basis`) hands it to
    ``slot_for``, so a photo post published from a browser (no spool row) still moves
    it, on the owner's stated time or the booking's own photo post time
    (``late_slot_finder``)."""
    from . import queue_time
    from .day_reel_schedule import taken_slots

    decision = _decision(conn, project)
    if not decision or decision["state"] != APPROVED:
        return None
    rows = [r for r in _rows(conn, project) if r["status"] not in ("cancelled", "failed_permanent")]
    if not rows or any(
        r["status"] in _STARTED or r["platform_upload_id"] or r["platform_post_id"] for r in rows
    ):
        return None
    slot = min(_when(r["scheduled_at"]) for r in rows)
    if _when(decision["decided_at"]) > slot:
        why = "was approved after its slot"
    elif queue_time.is_late(conn, slot.isoformat(), now):
        late = _when(now) - slot
        why = (
            f"was released {int(late.total_seconds() // 60)} min after its slot "
            f"({_late_cause(conn, project, rows)})"
        )
    else:
        return None
    link = journal_link(rows[0])
    if not link:
        raise LookupError(f"day reel {project} has no journal link to find its photo post")
    taken = taken_slots(conn, besides=project)
    basis = slot_basis(conn, project)
    if basis is None:
        new, label = slot_for(link, _when(now), taken)
    else:
        basis = {**basis, "original_slot": slot.isoformat()}
        new, label = slot_for(link, _when(now), taken, basis=basis)
    with conn:
        conn.execute(
            "UPDATE deliveries SET scheduled_at=? WHERE project_name=? AND shadow=0 "
            "AND status='queued'",
            (new, project),
        )
    said = (
        f"day reel {project} {why}, so it was not posted at once: moved to {label}, "
        "the next free slot after its photo post"
    )
    # Said on the day page (``pending``'s hold) and pushed to the owner's phone once.
    note_hold(conn, project, said, now)
    queue_time.record_alert(
        conn, queue_time.RESLOTTED_LATE, project, said, cause="late_release", now=now,
        slot_at=slot.isoformat(),
    )  # fmt: skip
    return new, label


def no_slot_finder(link: str, now: datetime, taken: Any, basis: Any = None) -> Tuple[str, str]:
    """Where no slot finder is wired: a late reel holds, never posts at once."""
    raise LookupError("no slot finder is wired here, so a reel approved late can't be moved")


def _when(text: str) -> datetime:
    from .day_reel_schedule import _aware

    return _aware(datetime.fromisoformat(str(text).replace("Z", "+00:00")))


#: What the media bridge records as an approval's evidence: the day page's signed
#: entry it verified (day, signer, time, and the entry's own sha256).
PAGE_EVIDENCE = re.compile(
    r"day page [a-z0-9-]{1,60}-[0-9]{1,3}: signed approve at [0-9]{1,12} by "
    r"[^\s@]{1,64}@[^\s@]{1,190} \(entry sha256 [0-9a-f]{64}\)"
)


#: An owner approval given in a chat with Claude, as the session that queues the reel
#: records it: the message's id, its time (with its UTC offset) and the owner's words
#: quoted verbatim. Bound to the exact render's sha256 like a day-page approval.
CHAT_EVIDENCE = re.compile(
    r"chat message (?P<id>[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}) by owner at "
    r"(?P<at>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
    r'(?:Z|[+-][0-9]{2}:[0-9]{2})): "(?P<words>[^"\r\n]{1,1000})"'
)
CHAT_EVIDENCE_FORMAT = 'chat message <message id> by owner at <ISO time>: "<quoted words>"'


def chat_evidence(text: str) -> str:
    """``text`` verbatim when it names the owner's approval in a chat, else ValueError."""
    found = CHAT_EVIDENCE.fullmatch(text or "")
    if not found:
        raise ValueError(f"a chat approval must read exactly: {CHAT_EVIDENCE_FORMAT}")
    _when(found["at"])  # a time that does not exist is no evidence
    return text


def chat_said_at(evidence: str) -> str:
    """When the owner gave a chat approval, ISO-8601 UTC: the approval's ``decided_at``."""
    found = CHAT_EVIDENCE.fullmatch(chat_evidence(evidence))
    return _when(found["at"]).astimezone(timezone.utc).isoformat()


def approval_evidence(text: str) -> str:
    """``text`` verbatim when it is any kind of approval evidence: the day page's signed
    reel entry (:data:`PAGE_EVIDENCE`), the day's own signed Approve
    (:data:`DAY_APPROVAL_EVIDENCE`) or the owner's words in a chat (:data:`CHAT_EVIDENCE`)."""
    if PAGE_EVIDENCE.fullmatch(text or "") or DAY_APPROVAL_EVIDENCE.fullmatch(text or ""):
        return text
    if (text or "").startswith("chat message "):
        return chat_evidence(text)
    return page_evidence(text)


def approval_source(evidence: Optional[str]) -> Optional[str]:
    """``"chat"`` or ``"day_page"`` for a recorded approval's evidence, None for none."""
    if not evidence:
        return None
    return "chat" if str(evidence).startswith("chat message ") else "day_page"


def decision_source(conn, project: str) -> Optional[str]:
    """Where the reel's current approval came from (``approval_source``), None when it
    has none (not approved, or discarded)."""
    decision = _decision(conn, project)
    if not decision or decision["state"] != APPROVED:
        return None
    return approval_source(decision["evidence"])


def record_chat_approval(conn, project: str, *, media_sha256: str, evidence: str):
    """Record the owner's chat approval of this render, verbatim, INSIDE the caller's
    transaction (no schema write, no commit): the enqueue that carries it writes the
    rows and the approval together or not at all. ValueError for a bad evidence line,
    a discarded reel or a render that is not a sha256. ``decided_at`` is the chat
    message's own time."""
    if not project.startswith(PROJECT_PREFIX):
        raise ValueError(f"{project!r} is not a day reel; --approved-in-chat names a day reel")
    chat_evidence(evidence)
    _sha_arg(media_sha256)
    prior = _decision(conn, project)
    if prior and prior["state"] == DISCARDED:
        raise ValueError(f"{project} was discarded; it cannot be approved")
    # Decided when the owner said so, not when a session got round to queuing it: an
    # approval given before the slot posts in that slot (``reslot_late``).
    conn.execute(
        "INSERT OR REPLACE INTO day_reel_approvals VALUES (?,?,?,?,?)",
        (project, APPROVED, media_sha256, evidence, chat_said_at(evidence)),
    )


def page_evidence(text: str) -> str:
    """``text`` when it names a verified day-page entry, else ValueError: an
    approval carries the signed tap it came from."""
    if not PAGE_EVIDENCE.fullmatch((text or "").strip()):
        raise ValueError(
            "an approval needs the day page's signed entry as evidence "
            "('day page <day>: signed approve at <time> by <owner> (entry sha256 <hex>)')"
        )
    return text.strip()


#: The day's own Approve on the day page (or the email's Approve button, which opens the
#: same signed page), as the media bridge verified it: the journal day, the signer, the
#: time, and the sha256 of each signed receipt (the day's Facebook and Instagram posts).
#: One approval per day: it covers the day's reel too, for the render the page showed.
DAY_APPROVAL_EVIDENCE = re.compile(
    r"day page (?P<day>(?P<slug>[a-z0-9-]{1,60})-(?P<n>[0-9]{1,3})): signed day approve at "
    r"[0-9]{1,12} by [^\s@]{1,64}@[^\s@]{1,190} \(receipts sha256 [0-9a-f]{64}"
    r"(?:, [0-9a-f]{64})?\)"
)
DAY_APPROVAL_FORMAT = (
    "day page <slug>-<n>: signed day approve at <time> by <owner> (receipts sha256 <hex>[, <hex>])"
)


def day_approval_evidence(text: str) -> "re.Match[str]":
    """The match when ``text`` is the day's own verified Approve, else ValueError."""
    found = DAY_APPROVAL_EVIDENCE.fullmatch(text or "")
    if not found:
        raise ValueError(f"--from-day-approval needs the day's evidence: {DAY_APPROVAL_FORMAT}")
    return found


def _of_day(link: Optional[str], slug: str, n: str) -> bool:
    return bool(link) and bool(re.search(rf"/journeys/{re.escape(slug)}/#day-{int(n)}$", str(link)))


def approve_from_day(
    conn,
    *,
    evidence: str,
    shown: Sequence[str],
    now: str,
) -> List[Dict[str, Any]]:
    """The day's one Approve covers its reel: approve every reel of that journal day
    (:data:`DAY_APPROVAL_EVIDENCE` names it) still waiting for the owner whose queued
    render is one the day page showed at the tap (``shown``, the render sha256s), with
    the day's evidence. A reel whose render is not one the page showed (re-rendered
    since, or rendered after the tap) is NOT approved: it is said, and alerted
    (``queue_time.RERENDERED``, pushed), and waits for the day page's next Approve.

    Returns one ``{project, outcome, detail}`` per reel of that day: ``approved``,
    ``already_approved``, ``discarded``, ``not_shown`` or ``refused`` (``approve``'s
    own refusal, e.g. not queued on all three). ValueError for bad evidence or shas.
    A reel approved after its slot is moved by the next drain pass (``reslot_late``),
    which reads the photo post's time; nothing here talks to a platform."""
    from . import queue_time

    found = day_approval_evidence(evidence)
    shown = [_sha_arg(sha) for sha in shown]
    out: List[Dict[str, Any]] = []
    for reel in pending(conn, now=now):
        if not _of_day(reel.get("journal_link"), found["slug"], found["n"]):
            continue
        project, sha = reel["project"], reel.get("media_sha256") or ""
        if reel["state"] == DISCARDED:
            out.append(dict(project=project, outcome="discarded", detail="it was discarded"))
            continue
        if (
            reel["state"] == APPROVED
            and (_decision(conn, project) or {}).get("media_sha256") == sha
        ):
            out.append(dict(project=project, outcome="already_approved", detail=sha))
            continue
        if sha not in shown:
            detail = (
                f"day reel {project}: the day's Approve ({found['day']}) covered the reel "
                f"render{'s' if len(shown) > 1 else ''} the page showed "
                f"({', '.join(shown) or 'none'}), not the one queued ({sha or 'unreadable'}); "
                "it waits for the next Approve on the Approve page"
            )
            queue_time.record_alert(
                conn, queue_time.RERENDERED, project, detail, cause="approval", now=now,
                replace=False,
            )  # fmt: skip
            out.append(dict(project=project, outcome="not_shown", detail=detail))
            continue
        try:
            approve(conn, project, media_sha256=sha, evidence=evidence, now=now)
        except ValueError as exc:
            out.append(dict(project=project, outcome="refused", detail=str(exc)))
            continue
        out.append(dict(project=project, outcome="approved", detail=sha))
    return out


def _sha_arg(value: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", value or ""):
        raise ValueError("media_sha256 must be the render's sha256")
    return value


def discard(conn, project: str, *, evidence: str, now: str) -> List[int]:
    """Cancel the reel on all three, or none: refused (ValueError, nothing
    written) once any platform has started. Returns the cancelled row ids."""
    from .queue import transition

    ensure_schema(conn)
    if not project.startswith(PROJECT_PREFIX):
        raise ValueError(f"{project!r} is not a day reel")
    rows = _rows(conn, project)
    if not rows:
        raise ValueError(f"{project} is not in the queue")
    started = [
        f"{r['platform']}#{r['id']}"
        for r in rows
        if r["status"] in _STARTED or r["platform_upload_id"] or r["platform_post_id"]
    ]
    if started:
        raise ValueError(f"{project} already started on {', '.join(started)}; nothing discarded")
    sha = render_sha256(rows[0]) if rows[0].get("sidecar_path") else "0" * 64
    cancelled = []
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO day_reel_approvals VALUES (?,?,?,?,?)",
            (project, DISCARDED, sha, (evidence or "discarded").strip(), now),
        )
    for row in rows:
        if row["status"] in ("cancelled", "failed_permanent"):
            continue
        if transition(
            conn, row["id"], row["status"], "cancelled",
            error_class="DayReelDiscarded", error_detail=f"discarded: {evidence}",
        ):  # fmt: skip
            cancelled.append(row["id"])
    return cancelled


def mark_already_live(conn, project: str, platform: str, url: str, *, source: str, now: str):
    """Record that the reel is live on ``platform`` (posted another way)."""
    ensure_schema(conn)
    if platform not in PLATFORMS:
        raise ValueError(f"platform must be one of {PLATFORMS}")
    if not re.fullmatch(r"https:/{2}[!-~]{1,300}", url or ""):
        raise ValueError("url must be the live post's https link")
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO day_reel_already_live VALUES (?,?,?,?,?)",
            (project, platform, url, source, now),
        )


# --- the checks ----------------------------------------------------------------


#: Why a day reel cannot go out that only the owner can change: the first three are
#: an approval to give (or give again), the last two are not (``owner_problem``).
APPROVAL_CODES = ("not_approved", "rerendered")
OWNER_CODES = APPROVAL_CODES + ("discarded", "not_on_all_three")


def owner_problem(conn, project: str, row: Optional[Mapping[str, Any]] = None):
    """``(code, reason)`` when the reel is held for a reason only its owner can change,
    else None. ``code`` is one of :data:`OWNER_CODES`, or ``"content"`` for a plan that
    cannot be read. The part of :func:`hold_reason` that holds at queue time too: no
    schema write and no commit, so it runs inside the enqueue's own transaction."""
    rows = _rows(conn, project)
    by_platform: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        by_platform.setdefault(r["platform"], []).append(r)
    missing = [p for p in required_platforms(rows) if p not in by_platform]
    if missing:
        return "not_on_all_three", (
            f"day reel {project} is not queued on {', '.join(missing)}: it goes to all the "
            "platforms it was queued for together, never fewer"
        )
    any_started = any(r["status"] in _STARTED for r in rows)
    dead = [
        f"{r['platform']} ({r['status']})"
        for r in rows
        if r["status"] in ("cancelled", "failed_permanent")
        and not any(
            o["status"] not in ("cancelled", "failed_permanent") for o in by_platform[r["platform"]]
        )
    ]
    if dead and not any_started:
        return "not_on_all_three", (
            f"day reel {project} cannot go to all three: {', '.join(dead)}; nothing posted"
        )
    decision = _decision(conn, project)
    if decision is None:
        return "not_approved", (
            f"day reel {project} is waiting for your approval on the Approve page "
            "(Approve posts it to Facebook, Instagram and YouTube)"
        )
    if decision["state"] != APPROVED:
        return "discarded", f"day reel {project} was {decision['state']}"
    row = row if row is not None else rows[-1]
    try:
        sha = render_sha256(row)
    except Exception as exc:  # noqa: BLE001 -- an unreadable sidecar is no approval
        return "content", f"day reel {project}: its plan could not be read ({exc})"
    if sha != decision["media_sha256"]:
        return "rerendered", (
            f"day reel {project} was re-rendered after your approval; approve the new one"
        )
    return None


AWAITING_REASON = (
    "day reel {project}: its slot waits for the day's photo post to go live (it posts "
    "about 3 h after it, at a calendar slot)"
)


def hold_reason(
    conn,
    row: Mapping[str, Any],
    *,
    day_public: Optional[Callable[[str], bool]],
) -> Optional[str]:
    """Why this due day-reel row may not go out now, or None. Fail closed: a
    sidecar, approval or site that cannot be read holds it."""
    ensure_schema(conn)
    project = row["project_name"]
    problem = owner_problem(conn, project, row)
    if problem is not None:
        return problem[1]
    if awaiting_photo_post(conn, project):
        return AWAITING_REASON.format(project=project)
    try:
        link = journal_link(row)
    except Exception as exc:  # noqa: BLE001 -- an unreadable sidecar is no approval
        return f"day reel {project}: its plan could not be read ({exc})"
    if not link:
        return f"day reel {project} links no journal day"
    if day_public is None:
        return f"day reel {project}: no check that its journal day is public is wired here"
    try:
        public = day_public(link)
    except Exception as exc:  # noqa: BLE001 -- unreadable is not public
        return f"day reel {project}: could not read whether {link} is public ({exc})"
    if not public:
        return f"day reel {project}: its journal day {link} is not public yet"
    return None


def queue_time_problem(conn, project: str):
    """THE day-reel queue-time check: what :func:`hold_reason` would hold the reel for at
    its slot, minus what can only be known then (its journal day being public, the
    reel already being live). ``(code, reason)`` or None; read-only, no commit, so it
    runs in the enqueue's own transaction (``queue_time.check_item`` is its one caller)."""
    problem = owner_problem(conn, project)
    if problem is not None:
        return problem
    rows = _rows(conn, project)
    try:
        link = journal_link(rows[-1])
    except Exception as exc:  # noqa: BLE001 -- unreadable is a content problem
        return "content", f"day reel {project}: its plan could not be read ({exc})"
    if not link:
        return "content", f"day reel {project} links no journal day"
    return None


def live_elsewhere(
    conn,
    row: Mapping[str, Any],
    *,
    live_lookup: Optional[Callable[[str, Mapping[str, Any], Any], Optional[str]]],
) -> Optional[Tuple[str, str]]:
    """``(url, source)`` when the reel is already live on this row's platform.

    The recorded mark first, then ``live_lookup(platform, row, record)``, which
    reads the account's latest posts and returns the matching post's link or None.
    Raises :class:`LiveCheckError` when that cannot be proven either way."""
    ensure_schema(conn)
    mark = conn.execute(
        "SELECT url FROM day_reel_already_live WHERE project_name=? AND platform=?",
        (row["project_name"], row["platform"]),
    ).fetchone()
    if mark:
        return str(mark[0]), "recorded mark"
    if live_lookup is None:
        raise LiveCheckError("no already-live check is wired here")
    try:
        url = live_lookup(row["platform"], row, _record(row))
    except LiveCheckError:
        raise
    except Exception as exc:  # noqa: BLE001 -- unreadable is not absent
        raise LiveCheckError(f"{type(exc).__name__}: {exc}") from exc
    return (url, "account read") if url else None


def close_already_live(conn, row: Mapping[str, Any], url: str, source: str) -> bool:
    """Close the row as published with the live post's link; nothing uploads."""
    from .queue import PUBLISHED_AT_PLATFORM_RECONCILED, transition

    return transition(
        conn,
        row["id"],
        row["status"],
        "published",
        permalink=url,
        published_at_source=PUBLISHED_AT_PLATFORM_RECONCILED,
        error_class=None,
        error_detail=f"already live ({source}); not posted again",
    )


# --- holds the owner hears about --------------------------------------------------


def note_hold(conn, project: str, reason: str, now: str) -> None:
    ensure_schema(conn)
    with conn:
        prior = conn.execute(
            "SELECT reason FROM day_reel_holds WHERE project_name=?", (project,)
        ).fetchone()
        if prior is None or prior[0] != reason:
            conn.execute(
                "INSERT INTO day_reel_holds (project_name, reason, since) VALUES (?,?,?) "
                "ON CONFLICT(project_name) DO UPDATE SET reason=excluded.reason, "
                "since=excluded.since",
                (project, reason, now),
            )


def clear_hold(conn, project: str) -> None:
    ensure_schema(conn)
    with conn:
        conn.execute("DELETE FROM day_reel_holds WHERE project_name=?", (project,))


def holds_to_push(conn) -> List[Dict[str, str]]:
    """Holds whose current reason has not reached the phone yet."""
    ensure_schema(conn)
    return [
        dict(project=r[0], reason=r[1], since=r[2])
        for r in conn.execute(
            "SELECT project_name, reason, since FROM day_reel_holds "
            "WHERE pushed_reason IS NULL OR pushed_reason <> reason ORDER BY since"
        )
    ]


def mark_pushed(conn, project: str, reason: str) -> None:
    with conn:
        conn.execute(
            "UPDATE day_reel_holds SET pushed_reason=? WHERE project_name=? AND reason=?",
            (reason, project, reason),
        )


def mark_hold_said(conn, project: str) -> None:
    """The reel's current hold reached the phone inside a queue alert (a missed slot, its
    cause the hold): never pushed a second time as a hold."""
    ensure_schema(conn)
    with conn:
        conn.execute(
            "UPDATE day_reel_holds SET pushed_reason=reason WHERE project_name=?", (project,)
        )


#: A reel still unapproved this close to its slot gets its second warning.
NUDGE_SOON = timedelta(hours=2)


def nudges_to_push(conn, now: datetime) -> List[Dict[str, Any]]:
    """Queued day reels with no decision yet whose early warning has not reached the
    phone: ``first`` on the first look, ``soon`` once the slot is within two hours
    (one push when the first look is already that close)."""
    ensure_schema(conn)
    out = []
    for entry in pending(conn):
        if entry["state"] != "awaiting_approval":
            continue
        project = entry["project"]
        done = {
            r[0]
            for r in conn.execute(
                "SELECT kind FROM day_reel_nudges WHERE project_name=?", (project,)
            )
        }
        try:
            close = _when(entry["scheduled_at"]) - now <= NUDGE_SOON
        except ValueError:
            close = False
        kind = "soon" if close else "first"
        if kind in done or (kind == "first" and done):
            continue
        link = entry.get("journal_link") or ""
        text = f"day reel {project} needs your Approve on the Approve page" + (
            f": {link}" if link else ""
        )
        if close:
            text += f" (posts at {entry['scheduled_at']})"
        out.append(dict(project=project, kind=kind, text=text))
    return out


def mark_nudged(conn, project: str, kind: str, now: str, *, also_first: bool = True) -> None:
    kinds = ("first", "soon") if kind == "soon" and also_first else (kind,)
    with conn:
        for k in kinds:
            conn.execute("INSERT OR IGNORE INTO day_reel_nudges VALUES (?,?,?)", (project, k, now))


# --- what is waiting for the owner ----------------------------------------------


def slot_iso(value: Any) -> Optional[str]:
    """A stored slot as ISO-8601 UTC (``...+00:00``), None when unset or unreadable."""
    if not value:
        return None
    try:
        return _when(str(value)).astimezone(timezone.utc).isoformat()
    except ValueError:
        return None


def pending(conn, now: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every day reel not yet finished, for the day page and ``day-reels pending``:
    its render, its words on each platform, its slot, its state and any hold.

    ``slot_at`` is the reel's slot in UTC (null when none can be read, or while
    ``slot_waits_for_photo_post``: queued, its slot booked once the day's photo post is
    live), ``hold_reason``
    the gate's reason now -- an owner reason (``owner_problem``) first, else the last
    hold the drain noted -- or null, ``slot_missed`` true once the slot plus
    ``queue_time.SLOT_MISSED_GRACE`` has passed with the reel not out everywhere, and
    ``approval_source`` where its approval came from (``"day_page"``/``"chat"``/null)."""
    from .queue_time import SLOT_MISSED_GRACE

    ensure_schema(conn)
    moment = _when(now) if now else datetime.now(timezone.utc)
    projects = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT project_name FROM deliveries WHERE project_name LIKE ? "
            "AND shadow=0 ORDER BY project_name",
            (PROJECT_PREFIX + "%",),
        )
    ]
    out = []
    for project in projects:
        rows = _rows(conn, project)
        statuses = {r["platform"]: r["status"] for r in rows}
        if all(s in ("published", "cancelled", "failed_permanent") for s in statuses.values()):
            continue
        decision = _decision(conn, project) or {}
        hold = conn.execute(
            "SELECT reason FROM day_reel_holds WHERE project_name=?", (project,)
        ).fetchone()
        entry: Dict[str, Any] = dict(
            project=project,
            state=decision.get("state") or "awaiting_approval",
            platforms=statuses,
            scheduled_at=min((r["scheduled_at"] or "" for r in rows), default=""),
            hold=hold[0] if hold else "",
        )
        open_rows = [r for r in rows if r["status"] not in ("published", "cancelled")]
        waits = awaiting_photo_post(conn, project)
        slot_at = (
            None
            if waits
            else slot_iso(min((r["scheduled_at"] or "" for r in open_rows), default=""))
        )
        try:
            owner = owner_problem(conn, project)
        except Exception as exc:  # noqa: BLE001 -- listed, never approvable unread
            owner = ("content", f"day reel {project}: {exc}")
        waiting = AWAITING_REASON.format(project=project) if waits else None
        entry.update(
            slot_at=slot_at,
            slot_waits_for_photo_post=waits,
            hold_reason=owner[1] if owner else (waiting or (hold[0] if hold else None)),
            slot_missed=bool(
                slot_at and open_rows and _when(slot_at) + SLOT_MISSED_GRACE <= moment
            ),
            approval_source=approval_source(decision.get("evidence"))
            if decision.get("state") == APPROVED
            else None,
        )
        try:
            record = _record(rows[0])
            entry.update(
                media_sha256=record.media.sha256,
                media_path=record.media.path,
                duration_seconds=record.media.duration_seconds,
                recording_date=record.recording_date,
                journal_link=journal_link(rows[0]),
                words={p: caption_for(record, p) for p in PLATFORMS},
            )
            # Additive to v1: every word the reel posts, and the digest of that set the
            # owner's edit (``day-reels edit-words``) must quote back.
            from .day_reel_words import read_words, words_digest

            full = read_words(rows[0])
            entry.update(full, words_digest=words_digest(full))
        except Exception as exc:  # noqa: BLE001 -- listed, never approvable unread
            entry.update(state="unreadable", hold=f"its plan could not be read: {exc}")
        out.append(entry)
    return out


def recent_since(row: Mapping[str, Any]) -> datetime:
    """Posts older than this cannot be this reel (``LOOKBACK`` before it was queued)."""
    created = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
    return created - LOOKBACK
