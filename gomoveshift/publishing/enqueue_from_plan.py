"""Read a Phase D publish-plan sidecar into the delivery queue.

Bridges ``phase_d._emit_publish_plan_sidecar`` (writer,
``<project>_publish_plan.json``) and ``queue.enqueue`` (durable spool):
for every short in the sidecar, enqueue one ``deliveries`` row per platform
in that short's ``routes.selected``. See
``docs/social-publishing-queue.md``.

Idempotent by construction: re-running over the same sidecar enqueues zero
new rows (``queue.enqueue`` is idempotent on the exact
``(project_name, short_index, platform, plan_hash)`` 4-tuple). A DIFFERENT
``plan_hash`` already ACTIVE for the same ``(project, short_index,
platform)`` is a genuine conflict — the plan changed under an in-flight
delivery — and surfaces as :class:`DeliveryPlanConflictError`, never
swallowed.

The sidecar is untrusted JSON on disk: malformed JSON, a missing key, or a
wrong-typed field raises :class:`PublishPlanSidecarError` naming the file
path, never a bare ``KeyError``/``TypeError``.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Collection, Optional, Tuple, Union

from .. import reel_title
from ..instagram_hashtags import InstagramHashtagCapError, assert_instagram_hashtags_within_cap
from . import day_reel_gate, drive_cadence, queue_time
from .dynamic_schedule import staggered_by_platform
from .first_comment import COMMENT_PLATFORMS, full_drive_comment_text, parent_is_public_at
from .models import KNOWN_PLATFORMS
from .queue import content_twin, enqueue_row, find_delivery, is_auth_blocked

logger = logging.getLogger(__name__)

#: staggered_by_platform only ever returns facebook/instagram entries, so
#: the platforms it's asked about here never needs to track a record's
#: actual routes.selected -- an entry for a platform the record didn't
#: route to is simply never looked up.
_STAGGERABLE_PLATFORMS = ("facebook", "instagram")


class PublishPlanSidecarError(ValueError):
    """Sidecar JSON is missing, malformed, or shaped wrong. Message names the file path."""


class DeliveryPlanConflictError(RuntimeError):
    """A different plan_hash is already ACTIVE for (project, short_index, platform)."""


@dataclass(frozen=True, slots=True)
class EnqueueResult:
    """Summary of one ``enqueue_from_plan_sidecar`` call."""

    enqueued: tuple[tuple[str, int, str, int], ...]  # (project, short_index, platform, id)
    already_present: tuple[tuple[str, int, str, int], ...]
    #: ``(project, short_index, reason)`` of every Short the final-text review refused,
    #: or whose content another live row already publishes; none of its platforms was enqueued.
    refused: tuple[tuple[str, int, str], ...] = field(default=())
    #: Each queued record's queue-time check (``queue_time.check_item``): its alerts,
    #: its notes on what only the slot can tell, and its approval source.
    checks: tuple = field(default=())

    @property
    def refused_count(self) -> int:
        return len(self.refused)

    @property
    def enqueued_count(self) -> int:
        return len(self.enqueued)

    @property
    def already_present_count(self) -> int:
        return len(self.already_present)


def _repair_instagram_hashtags(conn: sqlite3.Connection, path: Path) -> None:
    """Cut a plan written before Instagram's 5-hashtag cap to it before it is read
    (``instagram_hashtag_repair``), so its approved posts are queued, not refused. Never
    raises: whatever stays over the cap is refused by the gates below as before. The
    summary alert is recorded only outside a caller's open transaction (its own commit
    must not commit theirs); the change itself is still printed and logged."""
    from .instagram_hashtag_repair import repair_plan_file

    try:
        report = repair_plan_file(conn if not conn.in_transaction else None, path)
    except Exception as exc:  # noqa: BLE001 -- the gates still refuse an over-cap plan
        logger.warning("IG_HASHTAG_REPAIR skipped for %s (%s: %s)", path, type(exc).__name__, exc)
        return
    for line in report.lines():
        logger.warning(line)


def _load_sidecar(path: Path) -> dict:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PublishPlanSidecarError(f"publish-plan sidecar unreadable: {path}: {exc}") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PublishPlanSidecarError(
            f"publish-plan sidecar is not valid JSON: {path}: {exc}"
        ) from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("shorts"), list):
        raise PublishPlanSidecarError(f"publish-plan sidecar missing a 'shorts' list: {path}")
    return payload


def _field(record: dict, key: str, expected_type: type, path: Path, context: str) -> Any:
    if key not in record:
        raise PublishPlanSidecarError(
            f"publish-plan sidecar {path}: record missing {key!r} ({context})"
        )
    value = record[key]
    # bool is an int subclass -- reject it explicitly wherever int is expected.
    if expected_type is int and isinstance(value, bool):
        value_ok = False
    else:
        value_ok = isinstance(value, expected_type)
    if not value_ok:
        raise PublishPlanSidecarError(
            f"publish-plan sidecar {path}: {key!r} has the wrong type "
            f"(expected {expected_type.__name__}, got {type(value).__name__}) ({context})"
        )
    return value


def select_capped_shorts(shorts: list, max_shorts: Optional[int]) -> list:
    """The N lowest-``short_index`` records of ``shorts``, or all of them.

    Shared by the CLI so enqueue-time media verification covers exactly the
    shorts that will be spooled: a short past the cap is never published,
    so its media cannot be a reason to refuse the run. Records without a
    usable integer ``short_index`` sort last rather than raising -- the
    malformed-record error belongs to the caller that reads the field.
    """
    if max_shorts is None or max_shorts < 0 or len(shorts) <= max_shorts:
        return list(shorts)

    def rank(record: object) -> tuple[int, int]:
        if isinstance(record, dict) and isinstance(record.get("short_index"), int):
            return (0, record["short_index"])
        return (1, 0)

    return sorted(shorts, key=rank)[:max_shorts]


def sidecar_review_refusals(
    path: Path, records: list, *, only_selected: bool = True
) -> "dict[tuple[str, int], str]":
    """``(project, short_index) -> reason`` for every raw sidecar record in ``records``
    that ``youtube_adapter.short_review_refusal`` refuses: the review dispatch runs,
    asked at enqueue so a refused Short never takes a slot. A record that carries no
    YouTube payload or no sampled regions (a GPS-less Short, an asset sidecar) has no
    review to refuse and is not loaded."""

    def reviewable(raw: object) -> bool:
        payloads = raw.get("payloads") if isinstance(raw, dict) else None
        routes = raw.get("routes") if isinstance(raw, dict) else None
        selected = routes.get("selected") if isinstance(routes, dict) else None
        return bool(
            isinstance(payloads, dict)
            and payloads.get("youtube")
            and raw.get("sampled_regions")
            and (not only_selected or (isinstance(selected, list) and "youtube" in selected))
        )

    wanted = {
        (raw["project_name"], raw["short_index"])
        for raw in records
        if reviewable(raw) and "project_name" in raw and "short_index" in raw
    }
    if not wanted:
        return {}
    from .plan_io import PublishPlanFormatError, load_publish_plan
    from .youtube_adapter import short_review_refusal

    try:
        plan = load_publish_plan(path)
    except PublishPlanFormatError as exc:
        raise PublishPlanSidecarError(str(exc)) from exc
    refusals: dict = {}
    for record in plan.shorts:
        key = (record.project_name, record.short_index)
        if key in wanted and record.payloads.youtube is not None:
            reason = short_review_refusal(record)
            if reason:
                refusals[key] = reason
    return refusals


def _raise_refusal_incident(
    project_name: str,
    short_index: int,
    reason: str,
    path: Path,
    *,
    kind: str = "short_review_refused",
    why: str = "the final-text review refuses it",
    approved_in_chat: Optional[str] = None,
) -> None:
    """One open ``kind`` health incident per Short (``short_review_refused`` unless
    named; ``why`` says what refused it), written through the health store
    (``new_incident``). Deduped on its key: a repeated enqueue run finds the
    open row and leaves it as it was; a refusal with a new reason replaces it. The row's
    ``detail`` is the line ``health check`` pushes; a failed write never blocks the rest of the plan.
    It records the code that refused it (``refusal_rerun.code_version``) and, for a day reel,
    the chat approval it was queued with, so ``refusal_rerun`` can run it once more, the same
    way, when a new release runs."""
    from ..health.store import (
        default_data_root,
        default_incidents_dir,
        load_all,
        new_incident,
        safe_name,
        utc_iso,
        write_row,
    )
    from .refusal_rerun import code_version

    key = f"{kind}:{project_name}:{short_index}"
    try:
        incidents_dir = default_incidents_dir(default_data_root())
        rows, _bad = load_all(incidents_dir)
        prior = next((r for r in rows if r.get("key") == key and not r.get("resolved_at")), None)
        if prior is not None and prior.get("reason") == reason:
            return
        now = utc_iso()
        row = new_incident(
            kind,
            key,
            f"{kind}_{safe_name(project_name)}_{short_index}.json",
            prior["detected_at"] if prior else now,
            project=project_name,
            short_index=short_index,
            reason=reason,
            sidecar=str(path),
            code_version=code_version(),
            approved_in_chat=approved_in_chat,
            detail=(
                f"Short {short_index} of {project_name} was not enqueued: {why} ({reason}). "
                "It runs again by itself once, when a new release is installed."
            ),
        )
        write_row(incidents_dir, row)
    except OSError as exc:
        logger.warning("could not record the refusal incident %s: %s", key, exc)


def _refuse(
    conn,
    path: Path,
    project_name: str,
    short_index: int,
    reason: str,
    refused: list,
    *,
    shadow: bool,
    approved_in_chat: Optional[str],
    kind: str = "short_review_refused",
    why: str = "the final-text review refuses it",
) -> None:
    """One refused Short: its incident, its entry in ``refused``, and the code that
    judged it (``refusal_rerun.record``), so the next release runs it once more."""
    from .refusal_rerun import record, refusal_key

    refused.append((project_name, short_index, reason))
    _raise_refusal_incident(
        project_name, short_index, reason, path, kind=kind, why=why,
        approved_in_chat=approved_in_chat
        if project_name.startswith(day_reel_gate.PROJECT_PREFIX)
        else None,
    )  # fmt: skip
    if not shadow:  # a rehearsal's refusal is never run again
        record(conn, refusal_key(project_name, short_index), reason)


def content_title_key(title: object) -> Optional[str]:
    """A YouTube title as content identity: the body before its closing hashtags,
    whitespace collapsed, lowercased; ``None`` when nothing is left. Function-local
    import: ``pipeline`` imports from ``publishing`` (see models.py)."""
    if not isinstance(title, str):
        return None
    from ..pipeline.text_format import split_trailing_hashtags

    return " ".join(split_trailing_hashtags(title)[0].split()).lower() or None


def _content_identity(record: dict, platform: str) -> "tuple[Optional[str], Optional[str]]":
    """``(media sha256, title key)`` the row for ``platform`` stores; the title only on YouTube."""
    media = record.get("media")
    sha = media.get("sha256") if isinstance(media, dict) else None
    title = None
    if platform == "youtube":
        payloads = record.get("payloads")
        youtube = payloads.get("youtube") if isinstance(payloads, dict) else None
        title = content_title_key(youtube.get("title")) if isinstance(youtube, dict) else None
    return (sha if isinstance(sha, str) and sha else None), title


def _twin_refusal(conn, project_name: str, short_index: int, identities: dict) -> Optional[str]:
    """Why the record must not enqueue: another live row already publishes its media
    or (YouTube) its title on one of the platforms in ``identities`` (platform ->
    ``_content_identity``) -- see ``queue.content_twin``."""
    for platform, (sha, title) in identities.items():
        twin = content_twin(
            conn, project_name, short_index, platform, content_sha256=sha, content_title_key=title
        )
        if twin is not None:
            what = "media sha256" if sha and twin["content_sha256"] == sha else "title"
            return (
                f"duplicate_content:{platform} {what} matches delivery {twin['id']} "
                f"({twin['project_name']} #{twin['short_index']}, {twin['status']})"
            )
    return None


class _ChannelTexts:
    """The channel's live YouTube texts (``youtube_distinct.live_texts``), read once
    per sidecar, plus each Short this call spools, so two Shorts of one plan are
    compared too."""

    def __init__(self, conn, path: Path) -> None:
        self._conn, self._path = conn, path
        self._texts: Optional[list] = None
        self._records: Optional[dict] = None

    def text_of(self, raw: dict):
        """The record's YouTube ``PostText``: the text the adapter sends when the
        sidecar loads as a plan, else the raw payload's title and description."""
        from . import youtube_distinct

        if self._records is None:
            from .plan_io import load_publish_plan

            try:
                plan = load_publish_plan(self._path)
                self._records = {(r.project_name, r.short_index): r for r in plan.shorts}
            except (OSError, ValueError):  # a malformed record is the loop's error to raise
                self._records = {}
        key = (raw["project_name"], raw["short_index"])
        record = self._records.get(key)
        if record is not None and record.payloads.youtube is not None:
            title, description = youtube_distinct.sent_texts(record)
        else:
            payloads = raw.get("payloads")
            youtube = payloads.get("youtube") if isinstance(payloads, dict) else None
            youtube = youtube if isinstance(youtube, dict) else {}
            title = str(youtube.get("title") or "")
            description = str(youtube.get("description") or "")
        return youtube_distinct.PostText(*key, title, description)

    def heal(self, raw: dict):
        """A distinct text for the refused record from its own facts
        (``youtube_text_heal.heal``), written to the sidecar and to ``raw``; its
        ``PostText``, or ``None`` when none passes the same checks."""
        from .youtube_text_heal import heal, plan_ordinal, write_healed_text

        key = (raw["project_name"], raw["short_index"])
        record = (self._records or {}).get(key)
        if record is None or record.payloads.youtube is None or self._texts is None:
            return None
        healed = heal(record, plan_ordinal(self._path, *key), self._texts)
        if healed is None:
            return None
        try:
            write_healed_text(self._path, healed)
        except (OSError, ValueError) as exc:
            logger.warning("enqueue: healed text for %s #%s not written: %s", *key, exc)
            return None
        youtube = raw["payloads"]["youtube"]
        youtube["title"], youtube["description"] = healed.title, healed.description
        self._records[key] = healed.record
        return healed.text

    def refusal(self, text) -> Optional[str]:
        if text is None:
            return None
        from . import youtube_distinct

        if self._texts is None:
            self._texts = youtube_distinct.live_texts(self._conn)
        return youtube_distinct.find_near_duplicate(text, self._texts)

    def add(self, text) -> None:
        if self._texts is not None:
            self._texts.append(text)


def _platform_scheduled_at(
    by_platform: dict, platform: str, fallback: str, path: Path, context: str
) -> str:
    when = by_platform.get(platform)
    if when is None:
        return fallback
    if not isinstance(when, str) or not when.strip():
        raise PublishPlanSidecarError(
            f"publish-plan sidecar {path}: schedule.scheduled_at_utc_by_platform"
            f"[{platform!r}] is not a timestamp ({context})"
        )
    return when


def enqueue_from_plan_sidecar(
    conn: sqlite3.Connection,
    sidecar_path: Union[str, Path],
    *,
    shadow: bool = False,
    max_shorts: Optional[int] = None,
    order: Optional[Callable[[list], list]] = None,
    stagger_hours: Optional[int] = None,
    review: bool = True,
    route: str = queue_time.PIPELINE,
    await_approval: bool = False,
    approved_in_chat: Optional[str] = None,
    day_public: Optional[Callable[[str], bool]] = None,
    only: Optional[Collection[Tuple[str, int]]] = None,
) -> EnqueueResult:
    """Enqueue every ``routes.selected`` platform of every short in the
    sidecar at ``sidecar_path``. Returns a summary of new vs. already-present
    rows. Raises :class:`PublishPlanSidecarError` on a malformed sidecar and
    :class:`DeliveryPlanConflictError` when a different plan is already
    in flight for the same (project, short_index, platform).

    ``shadow=True`` spools every row as a rehearsal no drain path can
    publish (see ``queue.enqueue``), so a shadow run proves the chain end to
    end without leaving live ammunition in the spool.

    Each row carries its plan's ``schedule.scheduled_at_utc``, which
    ``dispatch._select_due`` enforces; a record without one is refused rather
    than spooled as publish-immediately.
    ``max_shorts=N`` spools only the N lowest ``short_index`` records --
    planner rank order, so the cap keeps the best shorts. This is a VOLUME
    decision applied in memory: the sidecar on disk is never rewritten, so
    the Gate C/D content hash still describes the plan a human approved and
    every spooled short is one that review covered.

    ``order=``, applied AFTER the cap: a callable taking the capped
    list of raw sidecar records and returning them reordered (typically
    ``functools.partial(dynamic_schedule.order_shorts, ...)``). It changes
    only the order rows are inserted in, never which shorts are selected --
    that stays ``select_capped_shorts``'s job.

    ``stagger_hours=`` fills a record's ``facebook``/``instagram``
    entries of ``schedule.scheduled_at_utc_by_platform`` with
    ``dynamic_schedule.staggered_by_platform`` when the sidecar didn't
    already carry an explicit one for that platform -- the sidecar's own
    per-platform value always wins, this only fills a gap.

    ``review=True`` asks ``short_review_refusal`` of every Short with a YouTube route
    before it is spooled: a Short the review would refuse at dispatch is not enqueued on
    any platform, raises one health incident naming the reason and is listed in
    ``EnqueueResult.refused``; the other records still enqueue.

    Every row stores its content identity (the record's media sha256, and on
    YouTube its normalised title, ``content_title_key``). A record whose identity
    another live row on the same platform already holds under a different
    ``(project, short_index)`` is refused the same way, with a
    ``duplicate_content_refused`` incident (``queue.content_twin`` says which rows
    count). Rows queued before the identity columns existed hold NULL and are not
    compared; nothing backfills them.

    Each record's rows are written in ONE transaction with its queue-time check
    (``queue_time.check_item``): ``route="hand"`` (a person queuing it: ``enqueue-plan``,
    ``enqueue-asset``, a console one-off) refuses with
    :class:`queue_time.QueueCheckRefusedError` and writes nothing for that record;
    ``route="pipeline"`` (the default, for ``day-reels process`` and the drive pipeline)
    keeps the rows and records an alert. ``await_approval`` lets a hand route queue a
    day reel still waiting for its approval (with a ``queued_unapproved`` alert);
    ``approved_in_chat`` records the owner's chat approval of the record's exact render
    in that same transaction. A shadow row is a rehearsal and is not checked.
    ``day_public(link)`` (``day_reels.journal_day_public``) is asked, BEFORE the write,
    whether each day reel's journal day is public; one that is not (or can't be read)
    is queued with a ``day_not_public`` alert recorded at once, never found at the slot.
    ``only`` limits the call to those ``(project, short_index)`` records (``refusal_rerun``
    runs one refused Short again through this same path).

    A Short whose YouTube text is near-identical to a live row is first given a distinct
    text from its own facts (``youtube_text_heal``); only when none passes is it refused.
    Every refusal records the code that judged it (``refusal_rerun``).
    """
    path = Path(sidecar_path)
    _repair_instagram_hashtags(conn, path)
    payload = _load_sidecar(path)
    if approved_in_chat:
        day_reel_gate.chat_evidence(approved_in_chat)  # a bad line refuses before any write
    if not shadow:
        queue_time.ensure_schema(conn)

    enqueued: list[tuple[str, int, str, int]] = []
    already_present: list[tuple[str, int, str, int]] = []
    checks: list[queue_time.CheckOutcome] = []

    capped = select_capped_shorts(payload["shorts"], max_shorts)
    if order is not None:
        capped = order(capped)
    if only is not None:
        wanted = set(only)
        capped = [
            r
            for r in capped
            if not isinstance(r, dict) or (r.get("project_name"), r.get("short_index")) in wanted
        ]

    refused: list[tuple[str, int, str]] = []
    refusals = (
        sidecar_review_refusals(path, [r for r in capped if isinstance(r, dict)]) if review else {}
    )

    # Read before the write transaction: a site read never holds the queue's lock.
    day_notes = _day_not_public(path, capped, day_public) if day_public and not shadow else {}
    channel = _ChannelTexts(conn, path)
    # Every row of this plan and every record's queue-time check commit together, or
    # nothing is written: a refusal (or a plan conflict) rolls the whole plan back.
    with conn:
        _enqueue_records(
            conn, path, capped, refusals=refusals, channel=channel, shadow=shadow,
            stagger_hours=stagger_hours, route=route, await_approval=await_approval,
            approved_in_chat=approved_in_chat, day_notes=day_notes, enqueued=enqueued,
            already_present=already_present, refused=refused, checks=checks,
        )  # fmt: skip

    return EnqueueResult(
        enqueued=tuple(enqueued),
        already_present=tuple(already_present),
        refused=tuple(refused),
        checks=tuple(checks),
    )


def _enqueue_records(
    conn: sqlite3.Connection,
    path: Path,
    capped: list,
    *,
    refusals: dict,
    channel: "_ChannelTexts",
    shadow: bool,
    stagger_hours: Optional[int],
    route: str,
    await_approval: bool,
    approved_in_chat: Optional[str],
    day_notes: dict,
    enqueued: list,
    already_present: list,
    refused: list,
    checks: list,
) -> None:
    """:func:`enqueue_from_plan_sidecar`'s record loop, run inside its transaction:
    it appends to ``enqueued``, ``already_present``, ``refused`` and ``checks``."""
    for record in capped:
        if not isinstance(record, dict):
            raise PublishPlanSidecarError(
                f"publish-plan sidecar {path}: a 'shorts' entry is not an object"
            )
        project_name = _field(record, "project_name", str, path, "record identity")
        short_index = _field(record, "short_index", int, path, "record identity")
        reason = refusals.get((project_name, short_index))
        if reason:
            _refuse(
                conn, path, project_name, short_index, reason, refused, shadow=shadow,
                approved_in_chat=approved_in_chat,
            )  # fmt: skip
            continue
        # A reel whose title or caption lead is only a place never takes a slot: held here,
        # with its incident, before the drain's own hold (owner, 2026-12-06).
        title_reason = reel_title.record_problem(record)
        if title_reason:
            _refuse(
                conn, path, project_name, short_index, title_reason, refused, shadow=shadow,
                approved_in_chat=approved_in_chat, kind=reel_title.REEL_TITLE_REFUSED_KIND,
                why="its title or caption names only a place, not what the reel shows",
            )  # fmt: skip
            continue
        context = f"project={project_name!r} short_index={short_index}"
        plan_hash = _field(record, "reviewed_plan_hash", str, path, context)
        # The plan's publish time goes ONTO the row: `dispatch._select_due`
        # gates on it, so a short cannot be published before its slot by any
        # drain path. A sidecar without one is refused rather than spooled as
        # publish-immediately -- three of the four platforms post the moment
        # they are called.
        schedule = record.get("schedule")
        if not isinstance(schedule, dict) or not isinstance(schedule.get("scheduled_at_utc"), str):
            raise PublishPlanSidecarError(
                f"publish-plan sidecar {path}: record missing schedule.scheduled_at_utc "
                f"({context}); without it the delivery would publish immediately"
            )
        scheduled_at = schedule["scheduled_at_utc"]
        # A platform whose own best-time window moved it off the shared
        # slot carries its own instant here. Absent platform -> the shared
        # slot, never NULL: `dispatch._select_due` treats a NULL as "due
        # now", so a missing entry must not become publish-immediately.
        by_platform = schedule.get("scheduled_at_utc_by_platform") or {}
        if not isinstance(by_platform, dict):
            raise PublishPlanSidecarError(
                f"publish-plan sidecar {path}: schedule.scheduled_at_utc_by_platform "
                f"is not an object ({context})"
            )
        if stagger_hours:
            try:
                base_dt = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise PublishPlanSidecarError(
                    f"publish-plan sidecar {path}: schedule.scheduled_at_utc is not a "
                    f"parseable timestamp ({context}): {exc}"
                ) from exc
            computed = staggered_by_platform(
                base_dt, stagger_hours=stagger_hours, platforms=_STAGGERABLE_PLATFORMS
            )
            by_platform = {
                **{platform: dt.isoformat() for platform, dt in computed.items()},
                **by_platform,
            }
        routes = record.get("routes")
        if not isinstance(routes, dict) or not isinstance(routes.get("selected"), list):
            raise PublishPlanSidecarError(
                f"publish-plan sidecar {path}: record missing routes.selected list ({context})"
            )

        for platform in routes["selected"]:
            if not isinstance(platform, str) or platform not in KNOWN_PLATFORMS:
                raise PublishPlanSidecarError(
                    f"publish-plan sidecar {path}: unknown platform {platform!r} ({context}); "
                    f"known platforms: {sorted(KNOWN_PLATFORMS)}"
                )
        # The same footage under another project or index (a day reel and the
        # drive Short of the same clip) is refused on every platform, before
        # any row is written, through the same path as a review refusal.
        identities = {p: _content_identity(record, p) for p in routes["selected"]}
        reason = _twin_refusal(conn, project_name, short_index, identities)
        if reason:
            _refuse(
                conn, path, project_name, short_index, reason, refused, shadow=shadow,
                approved_in_chat=approved_in_chat, kind="duplicate_content_refused",
                why="another queued or published delivery already carries the same content",
            )  # fmt: skip
            continue
        # A YouTube text near-identical to a live row on the channel is first given a
        # distinct text from the Short's own facts (``youtube_text_heal``), checked by the
        # same rule; only when none passes is it refused the same way (``youtube_distinct``).
        # A refused Short never takes a slot.
        text = channel.text_of(record) if "youtube" in routes["selected"] else None
        reason = channel.refusal(text)
        healed = channel.heal(record) if reason and not shadow else None
        if healed is not None:
            text, reason = healed, None
            identities = {p: _content_identity(record, p) for p in routes["selected"]}
        if reason:
            _refuse(
                conn, path, project_name, short_index, reason, refused, shadow=shadow,
                approved_in_chat=approved_in_chat, kind="near_duplicate_text_refused",
                why="its YouTube title or description is near-identical to a live post",
            )  # fmt: skip
            continue
        if text is not None and not shadow:
            channel.add(text)

        for platform in routes["selected"]:
            if drive_cadence.refuses_platform(project_name, platform, record=record):
                # The owner's drive cap is 0 on this platform: no row, so no slot to miss.
                logger.info(
                    "enqueue-plan: %s[%d] not queued on %s (no drive Shorts there)",
                    project_name, short_index, platform,
                )  # fmt: skip
                continue
            sha, title_key = identities[platform]
            existing_row = conn.execute(
                "SELECT id FROM deliveries WHERE project_name=? AND short_index=? "
                "AND platform=? AND plan_hash=?",
                (project_name, short_index, platform, plan_hash),
            ).fetchone()

            platform_at = _platform_scheduled_at(by_platform, platform, scheduled_at, path, context)
            first_comment = _first_comment_for(record, platform, platform_at, context)
            if platform == "instagram":
                _refuse_instagram_over_hashtag_cap(record, first_comment, path, context)
            try:
                delivery_id = enqueue_row(
                    conn,
                    project_name,
                    short_index,
                    platform,
                    plan_hash,
                    shadow=shadow,
                    sidecar_path=str(path),
                    scheduled_at=platform_at,
                    first_comment_text=first_comment,
                    content_sha256=sha,
                    content_title_key=title_key,
                )
            except sqlite3.IntegrityError as exc:
                active = find_delivery(conn, project_name, short_index, platform)
                active_hash = active["plan_hash"] if active else "<unknown>"
                raise DeliveryPlanConflictError(
                    "publish-plan CONFLICT: an ACTIVE delivery already exists for "
                    f"project={project_name!r} short_index={short_index} "
                    f"platform={platform!r} with plan_hash={active_hash!r}, but this "
                    f"sidecar carries a DIFFERENT plan_hash={plan_hash!r} ({path}). The "
                    "plan changed under an in-flight delivery -- resolve before "
                    "re-enqueuing."
                ) from exc

            key = (project_name, short_index, platform, delivery_id)
            if existing_row is not None:
                already_present.append(key)
            else:
                enqueued.append(key)
        if not shadow:
            checks.append(
                queue_time.check_item(
                    conn, project_name, short_index, route=route,
                    record=_plan_record(path, short_index), await_approval=await_approval,
                    approved_in_chat=approved_in_chat
                    if project_name.startswith(day_reel_gate.PROJECT_PREFIX)
                    else None,
                    day_not_public=day_notes.get((project_name, short_index)),
                )
            )  # fmt: skip


def _day_not_public(path: Path, records: list, day_public: Callable[[str], bool]) -> dict:
    """``{(project, short_index): why}`` for each day reel in ``records`` whose journal
    day is not public, or can't be read, or can't be found in its plan."""
    out = {}
    for raw in records:
        if not isinstance(raw, dict):
            continue
        project, index = raw.get("project_name"), raw.get("short_index")
        if not isinstance(project, str) or not project.startswith(day_reel_gate.PROJECT_PREFIX):
            continue
        record = _plan_record(path, index)
        link = day_reel_gate.record_journal_link(record) if record is not None else None
        if not link:
            out[(project, index)] = f"day reel {project} links no journal day to check"
            continue
        try:
            public = day_public(link)
        except Exception as exc:  # noqa: BLE001 -- unreadable is not public
            if is_auth_blocked(exc):
                raise  # a refused platform token is the pass's to pause, never "not public"
            out[(project, index)] = (
                f"day reel {project}: could not read whether its journal day {link} is "
                f"public ({exc}); it holds at its slot until it is"
            )
            continue
        if not public:
            out[(project, index)] = (
                f"day reel {project}: its journal day {link} is not public yet; it holds at "
                "its slot until the day is approved (public)"
            )
    return out


def _plan_record(path: Path, short_index: int):
    """The typed record ``short_index`` of the plan at ``path`` (what the drain will
    read back), for the queue-time check; None when it does not parse that way."""
    from .plan_io import load_publish_plan

    try:
        return next(r for r in load_publish_plan(path).shorts if r.short_index == short_index)
    except Exception:  # noqa: BLE001 -- the drain reports an unreadable record its own way
        return None


def _refuse_instagram_over_hashtag_cap(
    record: dict, first_comment: Optional[str], path: Path, context: str
) -> None:
    """Refuse the whole plan when the record's Instagram caption plus its Instagram
    first comment carry more than ``INSTAGRAM_MAX_HASHTAGS`` hashtags. Raised inside
    the plan's transaction, so nothing of it is written; never trimmed here (the
    builders trim with ``instagram_hashtags.trim_instagram_caption``)."""
    payload = (record.get("payloads") or {}).get("instagram")
    caption = payload.get("caption") if isinstance(payload, dict) else None
    try:
        assert_instagram_hashtags_within_cap(
            caption if isinstance(caption, str) else "", first_comment, where=context
        )
    except InstagramHashtagCapError as exc:
        raise PublishPlanSidecarError(f"publish-plan sidecar {path}: {exc}") from exc


def _first_comment_for(
    record: dict, platform: str, platform_at: str, context: str
) -> Optional[str]:
    """The record's own first comment for ``platform`` when it names any
    (``_own_first_comment``), else the full-drive one, or ``None`` (TikTok has
    no comment API; a record with no parent id is warned about and left for
    ``backfill_first_comment_text`` -- a comment must never block an enqueue).
    No comment when the drive is not public by ``platform_at``, the platform's
    own slot (``parent_is_public_at``): it would link a private video."""
    if platform not in COMMENT_PLATFORMS:
        return None
    named, text = _own_first_comment(record, platform)
    if named:
        return text
    if not parent_is_public_at(platform_at, record.get("parent_lf_publish_at")):
        logger.warning(
            "first comment not scheduled: the full drive is not public by the %s slot (%s)",
            platform,
            context,
        )
        return None
    try:
        return full_drive_comment_text(record.get("parent_lf_video_id") or "")
    except ValueError:
        logger.warning("no parent_lf_video_id, first comment not scheduled (%s)", context)
        return None


def _own_first_comment(record: dict, platform: str) -> Tuple[bool, Optional[str]]:
    """``(True, text)`` when the record names its own first comments
    (``first_comment_by_platform``, set by a route with no full drive to link,
    such as a day reel's journal day); ``text`` is ``None`` for a platform it
    leaves out. ``(False, None)`` when it names none: the full-drive link applies."""
    own = record.get("first_comment_by_platform")
    if not isinstance(own, dict):
        return False, None
    text = own.get(platform)
    return True, text.strip() if isinstance(text, str) and text.strip() else None


@dataclass(frozen=True, slots=True)
class BackfillResult:
    filled: int = 0
    skipped: int = 0


def backfill_first_comment_text(conn: sqlite3.Connection) -> BackfillResult:
    """Fill ``first_comment_text`` on existing YouTube/Instagram/Facebook rows
    that lack it, from the row's own sidecar record (matched on project and
    ``short_index``): the record's own comment when it names one, else the
    full-drive link. Idempotent; a row already posted is never touched; an
    unreadable sidecar or a missing parent id is skipped with a WARNING and
    never raises."""
    marks = ",".join("?" for _ in COMMENT_PLATFORMS)
    rows = conn.execute(
        "SELECT id, project_name, short_index, platform, sidecar_path, scheduled_at "  # noqa: S608
        "FROM deliveries "
        f"WHERE platform IN ({marks}) AND first_comment_posted_at IS NULL "
        "AND (first_comment_text IS NULL OR first_comment_text = '') ORDER BY id",
        COMMENT_PLATFORMS,
    ).fetchall()
    cache: dict = {}
    filled = skipped = 0
    for row in rows:
        text = _backfill_text(row, cache)
        if text is None:
            skipped += 1
            continue
        with conn:
            conn.execute(
                "UPDATE deliveries SET first_comment_text=? WHERE id=? "
                "AND first_comment_posted_at IS NULL "
                "AND (first_comment_text IS NULL OR first_comment_text = '')",
                (text, row["id"]),
            )
        filled += 1
    return BackfillResult(filled=filled, skipped=skipped)


def _backfill_text(row, cache: dict) -> Optional[str]:
    label = f"delivery {row['id']} ({row['project_name']} #{row['short_index']})"
    sidecar = row["sidecar_path"]
    if not sidecar:
        logger.warning("first-comment backfill: %s has no sidecar_path; skipped", label)
        return None
    if sidecar not in cache:
        try:
            payload = json.loads(Path(sidecar).read_text(encoding="utf-8"))
            shorts = payload["shorts"]
            if not isinstance(shorts, list):
                raise TypeError("'shorts' is not a list")
            cache[sidecar] = [r for r in shorts if isinstance(r, dict)]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("first-comment backfill: sidecar %s unreadable (%s)", sidecar, exc)
            cache[sidecar] = None
    records = cache[sidecar]
    if records is None:
        return None
    for record in records:
        if (
            record.get("short_index") == row["short_index"]
            and record.get("project_name") == row["project_name"]
        ):
            named, text = _own_first_comment(record, row["platform"])
            if named:
                return text
            if not parent_is_public_at(row["scheduled_at"], record.get("parent_lf_publish_at")):
                logger.warning(
                    "first-comment backfill: %s goes out before its full drive is public; skipped",
                    label,
                )
                return None
            try:
                return full_drive_comment_text(record.get("parent_lf_video_id") or "")
            except ValueError:
                break
    logger.warning("first-comment backfill: %s has no parent_lf_video_id; skipped", label)
    return None
