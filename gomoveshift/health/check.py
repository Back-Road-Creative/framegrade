"""``run_check``: run the detection rules, reconcile incident rows, push each new one once."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from . import cadence, drives, lf_schedule
from .store import code_sha, load_all, new_incident, utc_iso, write_row

logger = logging.getLogger(__name__)

_EVENTS = {
    "drive_failed": "health_drive_failed",
    "lf_slot_unbooked": "health_lf_slot_unbooked",
    "lf_slot_uncovered": "health_lf_slot_uncovered",
    "lf_slot_not_scheduled": "health_lf_slot_not_scheduled",
    "queue_stalled": "health_queue_stalled",
    "placeless_label_unverifiable": "health_placeless_label_unverifiable",
    "failure_unattended": "health_failure_unattended",
    "queued_short_refused": "health_queued_short_refused",
    "queued_short_stages_gone": "health_queued_short_stages_gone",
    "delivery_failed_permanent": "health_delivery_failed_permanent",
    "platform_auth_blocked": "health_platform_auth_blocked",
    "short_bad_run": "health_short_bad_run",
    "backlog_storage_refused": "health_backlog_storage_refused",
    "backlog_store_orphan": "health_backlog_store_orphan",
    "backlog_unlisted_footage": "health_backlog_unlisted_footage",
    "backlog_exclusion_invalid": "health_backlog_exclusion_invalid",
    "seo_feedback_stale": "health_seo_feedback_stale",
    "install_deferred": "health_install_deferred",
    "social_queue_gap": "health_social_queue_gap",
    "short_text_sync_refused": "health_short_text_sync_refused",
    "short_text_sync_crash": "health_short_text_sync_crash",
    "job_stalled": "health_job_stalled",
    "operator_hold_stale": "health_operator_hold_stale",
    "brand_time_zone_missing": "health_brand_time_zone_missing",
    "reel_flag_cannot_render": "health_reel_flag_cannot_render",
    "dispatch_stalled": "health_dispatch_stalled",
    "first_comment_failing": "health_first_comment_failing",
    "day_reel_hour_split": "health_day_reel_hour_split",
    # Written by ``enqueue_from_plan`` when a Short is not queued; pushed once each.
    "short_review_refused": "health_short_not_queued",
    "duplicate_content_refused": "health_short_not_queued",
    "near_duplicate_text_refused": "health_short_not_queued",
}

#: Kinds ``health sync-short-text`` owns end to end: it alone files, resolves and pushes them
#: (it holds a lock around its store write; ``run_check`` takes none, so it never writes, pushes
#: or resolves one). They are listed, and an open one keeps ``health check`` at exit 1.
_SYNC_OWNED = ("short_text_sync_refused", "short_text_sync_crash")

#: A queued Short the final-text review still refuses this close to its slot (or past it)
#: will fail at dispatch and its slot is never refilled; ``dispatch-queue`` already tried
#: to repair it, so a human must act.
QUEUED_REFUSED_WITHIN_H = 48

#: A YouTube row that ended ``failed_permanent`` this recently (``updated_at``) is "new": rule 8
#: raises for it once, and stops when it ages out, is recovered, or is one of JP's kept rows.
FAILED_PERMANENT_NEW_WITHIN_H = 72

#: ``health heal`` retries every open drive_failed row at least every 24 h (its backoff cap);
#: a row with no launch for 26 h (that cap plus two cron ticks) is one nothing is retrying.
UNATTENDED_AFTER_H = 26

#: Consecutive failed launches (no success between) that alarm a drive however recent the last
#: launch. Three matches the transient retry budget (``retry_policy.BUDGET``): a drive that has
#: relaunched three times and failed each time is not being healed, and the 26 h clock never
#: fires on it because every relaunch refreshes it (Courtmacsherry, 2026-11-17..19: ~10 failed
#: resumes across 9 SHAs with the alarm marked resolved).
UNATTENDED_AFTER_FAILURES = 3

#: Rule 14: the code root has pinned a ``gomoveshift-video`` version the ``.venv`` its services
#: actually run (media-bridge and the crons call ``.venv/bin/python``) still lacks for this long.
#: The clock starts when the pin landed (``pyproject.toml``'s mtime), not when a check first saw
#: it, so the first hourly check past this alarms (owner, 2026-12-03: "alarm within 30 min"; the
#: hourly cron is the remaining bound). Every launch path still refuses meanwhile.
INSTALL_DEFERRED_AFTER_MIN = 30

#: Rule 19: a job jobwatch marks ``stalled`` (no progress past its stall deadline, nanny alive) is
#: raised at once and pushed. It is never killed and restarted from here: a stalled job may be a
#: Phase D upload, and a kill between YouTube's insert and the receipt write uploads it twice
#: (Galley Head, 2026-12-03). The incident resolves when the job moves again or ends.
JOBWATCH_FILE = "jobwatch.json"
_TERMINAL_JOB_STATES = ("succeeded", "failed", "failed-no-output", "cancelled")

#: Rule 20: an operator hold (``no-auto-resume`` beside a drive's recipe, or the global
#: ``publish-hold``) this old raises an incident: a hold meant for an hour must not keep a drive,
#: or every publish, stopped for days with nobody told (it was a note only, ``failure_unattended``).
HOLD_STALE_AFTER_H = 12

#: Rule 21: the brand's ``brand.yaml`` names no known ``seo: cadence: timezone:``. Slot seeding,
#: the Waypost cadence and every schedule refuse such a brand rather than guess a zone, so no slot
#: is planned and nothing new is scheduled: raised and pushed the first tick it is seen.
#: Rule 23: the publishing drain (``dispatch-queue --apply``) has left no heartbeat for
#: ``dispatch_heartbeat.STALE_AFTER`` (or none at all) while a post is due within
#: ``DUE_WITHIN``: raised and pushed the first tick it is seen, so a drain whose cron
#: stopped is known before its next slot, not after (the missed-slot check runs inside the
#: drain and stops with it). Resolves when a pass writes a fresh heartbeat.
#: Rule 24: a post's first comment has failed and is still not posted
#: ``FIRST_COMMENT_TOLD_AFTER`` after the post went public (two hourly passes or more): the
#: comment drains only print a count in the cron log. One row per delivery, pushed once;
#: resolves when the comment posts.
#: Rule 25: a queued day reel's YouTube Short has its slot hour held by another Short
#: already uploaded or published there, so the drain will move it an hour or more past
#: its Facebook and Instagram reels (one YouTube Short per hour). Raised and pushed before
#: the slot; resolves once the reel is no longer split.
#: Rule 22: the interpreter that draws day reels (the code root's ``.venv``, not the one running
#: the check) cannot draw a flag (its stored flag pictures missing or unreadable, or no Pillow).
#: Every day reel whose country has a flag is held until it can: raised and pushed the first
#: tick it is seen, naming what is missing and the interpreter it checked.

_BACKFILL = ("resume_recipe", "log_path")
#: Fields of an already-open grouped ``seo_feedback_stale`` row that follow the live finding.
_REFRESH = ("detail", "count", "shorts", "decided_at", "ran_at")


#: Camera file names a grouped footage push lists before "and N more".
FOOTAGE_PUSH_NAMES = 10


def _footage_line(rows: List[Dict[str, Any]]) -> str:
    names = [str(r.get("name") or r["key"]) for r in rows]
    shown = ", ".join(names[:FOOTAGE_PUSH_NAMES])
    more = f" and {len(names) - FOOTAGE_PUSH_NAMES} more" if len(names) > FOOTAGE_PUSH_NAMES else ""
    return (
        f"{len(rows)} camera files are in no drive_backlog.yaml row and no "
        f"drive_backlog_excluded.yaml entry: {shown}{more}. Queue them as rows, or exclude "
        "them with a reason."
    )


def _line(row: Dict[str, Any]) -> str:
    if row["kind"] == "drive_failed":
        return drives.summary(row)
    if row["kind"] == "failure_unattended":
        return row["detail"]
    if row["kind"] == "queued_short_refused":
        return (
            f"Queued YouTube Short {row['delivery_id']} ({row['project']} #{row['short_index']}) "
            f"is slotted {row['scheduled_at']} and the final-text review refuses it: "
            f"{row['reason']}. dispatch-queue could not repair it; it will fail at its slot."
        )
    if row["kind"] == "queued_short_stages_gone":
        return (
            f"Queued YouTube Shorts {', '.join(map(str, row['delivery_ids']))} of {row['project']} "
            f"need a route re-measure, but {row['stages_dir']} no longer has "
            f"{', '.join(row['missing'])}: dispatch-queue refuses them every tick and cannot "
            f"repair them. Re-render {row['project']}'s footage audit-only, uploads off, into a "
            "separate stage root with its own owner record (a supersede refuses once uploads "
            "exist), then `gomoveshift queue remeasure-short-route --id <id> --stages-dir "
            "<new _stages> --rendered-shorts <its shorts dir> --apply`."
        )
    if row["kind"] == "delivery_failed_permanent":
        return (
            f"YouTube delivery {row['delivery_id']} ({row['project']} #{row['short_index']}, slot "
            f"{row['scheduled_at']}) failed permanently ({row['error_class']}); its slot is not "
            "refilled and it is not retried. dispatch-queue requeues a review refusal once the "
            "review passes."
        )
    if row["kind"] == "platform_auth_blocked":
        return (
            f"{row['platform']} is paused: it refused the access token ({row['reason']}). "
            "Nothing posts there until it is re-authorized and the platform resumed in the "
            "console; its queued posts wait, none failed."
        )
    if row["kind"] == "backlog_storage_refused":
        return (
            f"health backlog could not launch {row.get('project') or 'the next row'} for "
            f"{row['region']}: {row['reason']}. No {row['region']} drive launches until space is freed."
        )
    if row["kind"] == "lf_slot_unbooked":
        return f"LF slot {row['slot']} ({row['region']}) is inside 48 h with nothing booked and a drive ready."
    if row["kind"] == lf_schedule.KIND:
        return lf_schedule.line(row)
    if row["kind"] == "lf_slot_uncovered":
        nxt = row.get("next_drive")
        todo = (
            f"next drive to audit: {nxt}"
            if nxt
            else f"drive_backlog.yaml has no {row['region']} row left to audit"
        )
        return f"LF slot {row['slot']} ({row['region']}) has no ready drive; {todo}."
    if row["kind"] == "placeless_label_unverifiable":
        why = f"claims {', '.join(row['claims'])}" if row.get("claims") else "no claim words"
        return (
            f"drive_backlog.yaml row {row['project']} carries placeless_label {row['label']!r} "
            f"({why}): a placeless label is a last resort, so the row never launches unattended. "
            "Give it bracket_gpx (the fixes files of the drives before and after) instead; run "
            "--placeless-label by hand only when no bracket exists."
        )
    if row["kind"] == "backlog_store_orphan":
        return (
            f"Store project {row['project']} is in no drive_backlog.yaml row and no "
            "drive_backlog_excluded.yaml entry's project: add the row, or exclude it with a reason."
        )
    if row["kind"] == "backlog_unlisted_footage":
        return (
            f"Camera file {row['name']} in {row['directory']} is in no drive_backlog.yaml row "
            "and no drive_backlog_excluded.yaml entry: queue it as a row, or exclude it with a reason."
        )
    if row["kind"] == "backlog_exclusion_invalid":
        where = "file" if row["entry"] is None else f"entry {row['entry']}"
        return f"drive_backlog_excluded.yaml {where} breaks the contract: {row['detail']}."
    if row["kind"] == "short_bad_run":
        runs = ", ".join(f"{s['project']}#{s['index']} ({s['views']})" for s in row["shorts"])
        return (
            f"{row['n']} settled Shorts in a row are under {row['threshold_views']:g} day-7 views "
            f"(channel median {row['median_views']:g}): {runs}; causes are in the incident row."
        )
    if row["kind"] == "release_behind":
        from .. import release_guard  # noqa: PLC0415

        return release_guard.message(row)
    if row["kind"] == "install_deferred":
        pinned, running = row["pinned_version"], row.get("running_version")
        if row["installed_version"] != pinned:
            what = f"the published venv still has {row['installed_version']}"
        else:
            what = f"the .venv the services run ({row.get('venv')}) still has {running}"
        return (
            f"The code root pins gomoveshift-video {pinned} but {what} (since "
            f"{row['pending_since']}): the released fix is not what is running. Check the "
            "VENV LEFT / DEFERRED sync logs and what is keeping the service live."
        )
    if row["kind"] == "job_stalled":
        return (
            f"Job {row['name']} ({row['run_id']}) has made no progress since "
            f"{row['stalled_since']} (jobwatch: stalled) and is still running. Nothing restarts "
            f"it automatically (a kill mid-upload can upload twice): look at {row['log']} and stop "
            "it by hand if it is hung; health heal resumes it from its checkpoint once it fails."
        )
    if row["kind"] == "operator_hold_stale":
        what = "every publish" if row.get("drive") is None else f"drive {row['drive']}"
        return (
            f"An operator hold has kept {what} stopped since {row['held_since']} (over "
            f"{HOLD_STALE_AFTER_H} h): {row['marker']} says {row['note']!r}. Nothing resumes or "
            "publishes it until that file is removed; remove it, or keep it on purpose."
        )
    if row["kind"] == "brand_time_zone_missing":
        return (
            f"The brand's time zone cannot be read ({row['why']}): no slot is planned and nothing "
            f"new is scheduled until {row['brand_yaml']} names one under `seo: cadence: timezone:`."
        )
    if row["kind"] == "reel_flag_cannot_render":
        return (
            f"This host cannot draw a day reel's flag ({row['why']}; checked with "
            f"{row['python']}, {row.get('python_from') or 'the reels interpreter'}): every day "
            "reel whose country has a flag is held until it can."
        )
    if row["kind"] == "social_queue_gap":
        return (
            f"The {row['platform']} social queue has nothing scheduled on {row['date']}, the first "
            f"empty day in the next {cadence.QUEUE_RUNWAY_DAYS}: queue Shorts for it before it arrives."
        )
    if row.get("detail"):
        return str(row["detail"])
    return f"{row['due_deliveries']} publishing deliveries are due and nothing has touched the queue in {row['quiet_hours']} h."


def _when(text: Any) -> Optional[datetime]:
    try:
        moment = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _failed_streak(attempts: List[Dict[str, Any]]) -> int:
    """Consecutive launched attempts whose run failed, newest back to the last success. A launch
    still running, a refusal and a pre-flight failure (no work started) neither add nor reset."""
    timed = [(w, a) for a in attempts if (w := _when(a.get("at"))) is not None]
    streak = 0
    for _w, att in sorted(timed, key=lambda t: t[0], reverse=True):
        if att.get("action") != "launched":
            continue
        if att.get("outcome") == "succeeded":
            break
        if att.get("outcome") == "failed":
            streak += 1
    return streak


def _budget_spent(rows: List[Dict[str, Any]], attempts: List[Dict[str, Any]]) -> Optional[str]:
    """The retry policy's own refusal text when the drive's failure class has used its launches
    under the fingerprint it failed under, and the newest launch is over (so no relaunch is due);
    else ``None``. Publish-only is heal's refusal by design (``health publish`` owns it), and a
    row filed before fingerprints has no class: neither is a spent budget."""
    from . import retry_policy

    stamped = [r for r in rows if (r.get("failure_fingerprint") or {}).get("hash")]
    if not stamped:
        return None
    stamp = max(stamped, key=lambda r: str(r.get("failed_at") or ""))["failure_fingerprint"]
    klass, fph = stamp.get("class") or retry_policy.UNKNOWN, stamp["hash"]
    launches = [a for a in attempts if a.get("action") == "launched"]
    used = retry_policy.launched_count(launches, fph)
    newest = max(launches, key=lambda a: str(a.get("at") or ""), default=None)
    if klass == retry_policy.PUBLISH_ONLY or not used or (newest or {}).get("outcome") != "failed":
        return None
    return retry_policy.refusal(klass, fph, launched=used, failed_under=False)


def unattended_incidents(
    drive_rows: List[Dict[str, Any]], now: datetime, now_iso: str, notes: List[str]
) -> List[Dict[str, Any]]:
    """Rule 6: one ``failure_unattended`` incident per open drive_failed row nothing is retrying.

    Unattended: the newest ``launched`` attempt across every row sharing the ``resume_recipe``
    (siblings are one drive's stages) is over ``UNATTENDED_AFTER_H`` old -- or there is none and
    ``failed_at`` is -- or the row's newest attempt is ``refused`` (heal can never relaunch it).
    An operator hold (``no-auto-resume``) is deliberate: noted as held, never an alarm."""
    from . import resume
    from .store import new_incident, safe_name

    limit = timedelta(hours=UNATTENDED_AFTER_H)
    launched: Dict[Any, datetime] = {}
    by_group: Dict[Any, List[Dict[str, Any]]] = {}
    for row in drive_rows:
        by_group.setdefault(row.get("resume_recipe") or row["key"], []).append(row)
    for row in drive_rows:
        for att in row.get("resume_attempts") or []:
            when = _when(att.get("at"))
            if att.get("action") == "launched" and when:
                key = row.get("resume_recipe") or row["key"]
                launched[key] = max(when, launched.get(key, when))
    out: List[Dict[str, Any]] = []
    # one incident per drive: its heal resumes and its stage siblings are that drive
    emitted: set = set()
    for row in drive_rows:
        root = min(drives.heal_origins(str(row["drive"])) or {str(row["drive"])}, key=len)
        group = row.get("resume_recipe") or root
        if group in emitted or root in emitted:
            continue
        recipe = row.get("resume_recipe")
        attempts = row.get("resume_attempts") or []
        last = _when(attempts[-1].get("at")) if attempts else None
        newest = launched.get(recipe or row["key"])
        group_rows = by_group.get(recipe or row["key"], [row])
        group_atts = [a for r in group_rows for a in r.get("resume_attempts") or []]
        streak, spent = _failed_streak(group_atts), _budget_spent(group_rows, group_atts)
        if attempts and attempts[-1].get("action") == "refused":
            reason = attempts[-1].get("reason") or "no reason given"
            why = f"heal refused it ({reason}) and can never relaunch it"
        elif streak >= UNATTENDED_AFTER_FAILURES:
            why = (
                f"its last {streak} launches in a row failed (alarm at "
                f"{UNATTENDED_AFTER_FAILURES}) and heal is not fixing it"
            )
        elif spent:
            why = f"its retry budget is spent ({spent})"
        else:
            ref = newest or _when(row.get("failed_at"))
            if ref is None or now - ref <= limit:
                continue
            what = "last launched attempt" if newest else "failed, with no attempt,"
            why = f"{what} {ref.isoformat()} is over {UNATTENDED_AFTER_H} h ago and nothing is retrying it"
        if recipe and resume.is_held(Path(recipe)):
            notes.append(f"{row['drive']} is held (no-auto-resume): {why}")
            continue
        where = " / ".join(x for x in (row.get("phase"), row.get("gate")) if x) or "unknown gate"
        stamp = last or newest or _when(row.get("failed_at"))
        emitted.update((group, root))
        out.append(
            new_incident(
                "failure_unattended",
                f"failure_unattended:{root}",
                f"failure_unattended_{safe_name(root)}.json",
                now_iso,
                drive=root,
                last_attempt_at=stamp.isoformat() if stamp else None,
                detail=f"Drive {root} failed at {where} and is unattended: {why}.",
            )
        )
    return out


def queued_short_refused_incidents(
    db_path: Path, now: datetime, now_iso: str, notes: List[str]
) -> List[Dict[str, Any]]:
    """Rule 7: one ``queued_short_refused`` incident per queued, non-shadow YouTube row whose
    slot is within ``QUEUED_REFUSED_WITHIN_H`` of ``now`` (or past) and whose final-text review
    still refuses it. Read-only: the queue opens ``mode=ro`` and the review writes nothing.
    A row whose sidecar cannot be read proves nothing either way: noted, no incident."""
    import sqlite3

    from ..publishing.queue_repair import QUEUED_YOUTUBE_SQL, row_refusal
    from .store import new_incident

    limit = now + timedelta(hours=QUEUED_REFUSED_WITHIN_H)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(QUEUED_YOUTUBE_SQL).fetchall()
    finally:
        conn.close()
    out: List[Dict[str, Any]] = []
    for row in rows:
        slot = _when(row["scheduled_at"]) if row["scheduled_at"] else None
        if slot is None or slot > limit or not row["sidecar_path"]:
            continue
        try:
            reason = row_refusal(row)
        except Exception as exc:  # noqa: BLE001 -- unreadable sidecar: reported, never fatal
            notes.append(f"rule 7: delivery {row['id']} not reviewed: {type(exc).__name__}: {exc}")
            continue
        if reason is None:
            continue
        out.append(
            new_incident(
                "queued_short_refused",
                f"queued_short_refused:{row['id']}",
                f"queued_short_refused_{row['id']}.json",
                now_iso,
                delivery_id=row["id"],
                project=row["project_name"],
                short_index=row["short_index"],
                scheduled_at=slot.isoformat(),
                reason=" ".join(reason.split()),
            )
        )
    return out


def _remeasure_refused(db_path: Path, delivery_id: int) -> bool:
    """True when the final-text review refuses the row, so ``dispatch-queue``'s repair
    runs on it (and re-measures its route once the tags are fixed). A row the review
    passes is never repaired and needs no stages: a day reel, which carries no route
    record, posts as it is. An unreadable row proves nothing: counted as refused."""
    import sqlite3

    from ..publishing.queue_repair import row_refusal

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute("SELECT * FROM deliveries WHERE id=?", (delivery_id,)).fetchone()
        finally:
            conn.close()
        refusal = row_refusal(row) if row is not None else "gone"
    except Exception:  # noqa: BLE001 -- an unreadable record holds, as remeasure_holds does
        return True
    return refusal is not None


def stages_gone_incidents(
    db_path: Path, stages_dir_for: Callable[[Path, str], Path], now_iso: str
) -> List[Dict[str, Any]]:
    """Rule 17: one ``queued_short_stages_gone`` incident per project whose queued YouTube Short
    needs a route re-measure (``stage_owners.remeasure_holds``) while a file that re-measure reads
    is gone from the project's ``_stages``. ``dispatch-queue``'s repair can only refuse such a row,
    at every tick and with no deadline; only a re-render brings the stages back. A row whose
    sidecar cannot be read proves nothing: no incident. Read-only."""
    from ..publishing.route_remeasure import remeasure_inputs
    from .stage_owners import remeasure_holds
    from .store import safe_name

    out: List[Dict[str, Any]] = []
    for project, holds in sorted(remeasure_holds(db_path).items()):
        ids: List[int] = []
        missing: List[str] = []
        stages: Optional[Path] = None
        for hold in holds:
            if hold.date is None or not _remeasure_refused(db_path, hold.delivery_id):
                continue
            where = stages_dir_for(Path(hold.sidecar), project)
            gone = [p.name for p in remeasure_inputs(where, hold.date).values() if not p.is_file()]
            if gone:
                stages = stages or where
                ids.append(hold.delivery_id)
                missing += [g for g in gone if g not in missing]
        if ids:
            out.append(
                new_incident(
                    "queued_short_stages_gone",
                    f"queued_short_stages_gone:{project}",
                    f"queued_short_stages_gone_{safe_name(project)}.json",
                    now_iso,
                    project=project,
                    delivery_ids=ids,
                    stages_dir=str(stages),
                    missing=missing,
                )
            )
    return out


def failed_permanent_incidents(
    db_path: Path, now: datetime, now_iso: str, notes: List[str]
) -> List[Dict[str, Any]]:
    """Rule 8: one ``delivery_failed_permanent`` incident per non-shadow YouTube delivery that
    ended ``failed_permanent`` within ``FAILED_PERMANENT_NEW_WITHIN_H`` of ``now`` and has not
    been recovered. JP's kept rows (``JP_KEPT_FAILED_PERMANENT_IDS``) never raise. Read-only
    (queue opened ``mode=ro``)."""
    import sqlite3

    from ..publishing.queue_slot_refill import JP_KEPT_FAILED_PERMANENT_IDS
    from .store import new_incident

    cutoff = now - timedelta(hours=FAILED_PERMANENT_NEW_WITHIN_H)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT d.* FROM deliveries d WHERE d.platform='youtube' AND d.shadow=0 "
            "AND d.status='failed_permanent' AND NOT EXISTS "
            "(SELECT 1 FROM deliveries r WHERE r.recovers_delivery_id=d.id) ORDER BY d.id"
        ).fetchall()
    finally:
        conn.close()
    out: List[Dict[str, Any]] = []
    for row in rows:
        ended = _when(row["updated_at"])
        if row["id"] in JP_KEPT_FAILED_PERMANENT_IDS or ended is None or ended < cutoff:
            continue
        out.append(
            new_incident(
                "delivery_failed_permanent",
                f"delivery_failed_permanent:{row['id']}",
                f"delivery_failed_permanent_{row['id']}.json",
                now_iso,
                delivery_id=row["id"],
                project=row["project_name"],
                short_index=row["short_index"],
                scheduled_at=row["scheduled_at"],
                error_class=row["error_class"] or "unknown",
            )
        )
    return out


def auth_blocked_incidents(db_path: Path, now_iso: str) -> List[Dict[str, Any]]:
    """Rule 16: one ``platform_auth_blocked`` incident per platform that dispatch paused because
    it refused the access token (``queue.AUTH_BLOCKED_PAUSE_REASON``). Every platform, like
    rule 8 is for YouTube failures: the pause holds every queued post, so it must be seen.
    Resolved once the pause is lifted. Read-only (queue opened ``mode=ro``)."""
    import sqlite3

    from ..publishing.queue import AUTH_BLOCKED_PAUSE_REASON
    from .store import new_incident

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT platform, paused_at, reason FROM platform_pauses "
            "WHERE reason = ? OR reason LIKE ? ORDER BY platform",
            (AUTH_BLOCKED_PAUSE_REASON, f"{AUTH_BLOCKED_PAUSE_REASON} %"),
        ).fetchall()
    finally:
        conn.close()
    return [
        new_incident(
            "platform_auth_blocked",
            f"platform_auth_blocked:{row['platform']}",
            f"platform_auth_blocked_{row['platform']}.json",
            now_iso,
            platform=row["platform"],
            paused_at=row["paused_at"],
            reason=row["reason"][len(AUTH_BLOCKED_PAUSE_REASON) :].strip() or "unknown",
        )
        for row in rows
    ]


def _next_drives(store: Any, regions: List[str], notes: List[str]) -> Dict[str, Optional[str]]:
    """Region -> the ``drive_backlog.yaml`` project to audit next (rule 2b names it)."""
    from seo_manager.scheduling import backlog

    from ..paths import drive_backlog_path

    path = drive_backlog_path()
    if not path.is_file():
        notes.append(f"{path} absent: rule 2b pages without naming a drive")
        return {}
    rows = backlog.load(path)
    return {
        region: (row.project if (row := backlog.next_row(rows, region, store)) else None)
        for region in regions
    }


def _backlog_rows(notes: List[str]) -> Optional[List[Any]]:
    """The ``drive_backlog.yaml`` rows, or ``None`` (noted) when unreadable: an unreadable
    backlog proves nothing either way, so it must not close an open incident."""
    try:
        from seo_manager.scheduling import backlog

        from ..paths import drive_backlog_path

        path = drive_backlog_path()
        if not path.is_file():
            notes.append(f"{path} absent: rule 5 not evaluated")
            return None
        return list(backlog.load(path))
    except Exception as exc:  # noqa: BLE001 -- a broken rule is reported, never fatal
        notes.append(f"rule 5 not evaluated: {type(exc).__name__}: {exc}")
        return None


def placeless_label_incidents(rows: List[Any], now_iso: str) -> List[Dict[str, Any]]:
    """Rule 5: one incident per backlog row carrying a ``placeless_label``, which the launcher
    always refuses (``launch.placeless_label_skip_reason``): a placeless label is a last resort
    and the row should carry ``bracket_gpx`` instead. It is surfaced here, open for as long as
    the yaml carries the label, instead of parking silently."""
    from ..pipeline.validation.content_gates import placeless_label_claimed_words
    from .launch import placeless_label_skip_reason
    from .store import new_incident, safe_name

    out: List[Dict[str, Any]] = []
    for row in rows:
        label = getattr(row, "placeless_label", "") or ""
        reason = placeless_label_skip_reason(label) if label else None
        if not reason:
            continue
        project = row.project
        out.append(
            new_incident(
                "placeless_label_unverifiable",
                f"placeless_label_unverifiable:{project}",
                f"placeless_label_{safe_name(str(project))}.json",
                now_iso,
                project=project,
                label=label,
                claims=placeless_label_claimed_words(label),
                reason=reason,
            )
        )
    return out


def dispatch_stalled_rows(config: Any, now: datetime, now_iso: str) -> List[Dict[str, Any]]:
    """Rule 23: one ``dispatch_stalled`` row when the drain's heartbeat is stale while a post
    is due (:func:`publishing.dispatch_heartbeat.stalled_finding`)."""
    from ..publishing.dispatch_heartbeat import stalled_finding  # noqa: PLC0415

    finding = stalled_finding(Path(config.seo.storage_path), now)
    if finding is None:
        return []
    return [
        new_incident(
            "dispatch_stalled", "dispatch_stalled", "dispatch_stalled.json", now_iso, **finding
        )
    ]


#: Rule 24's grace: a comment failing this long after its post went public has been
#: tried on two hourly passes at least (it is due five minutes after the publish).
FIRST_COMMENT_TOLD_AFTER = timedelta(hours=2)


def _read_queue(config: Any, sql: str, params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
    """Rows of the live queue, read-only; empty when there is no queue."""
    import sqlite3  # noqa: PLC0415

    db = Path(str(config.seo.storage_path)) / "social_queue.sqlite3"
    if not db.is_file():
        return []
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()


def first_comment_failing_rows(config: Any, now: datetime, now_iso: str) -> List[Dict[str, Any]]:
    """Rule 24: one row per public post whose first comment failed and is not posted."""
    rows = _read_queue(
        config,
        "SELECT id, project_name, short_index, platform, published_at, first_comment_error, "
        "first_comment_attempts FROM deliveries WHERE shadow=0 AND status='published' "
        "AND first_comment_text IS NOT NULL AND first_comment_text <> '' "
        "AND first_comment_posted_at IS NULL AND first_comment_removed_at IS NULL "
        "AND first_comment_error IS NOT NULL AND first_comment_error <> ''",
    )
    out = []
    for row in rows:
        try:
            public = datetime.fromisoformat(str(row["published_at"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        if public.tzinfo is None:
            public = public.replace(tzinfo=timezone.utc)
        if now - public < FIRST_COMMENT_TOLD_AFTER:
            continue
        detail = (
            f"{row['platform']} {row['project_name']} short {row['short_index']}: its first "
            f"comment has not posted since it went public at {row['published_at']} "
            f"({row['first_comment_attempts'] or 0} refusal(s) counted): "
            f"{str(row['first_comment_error'])[:300]}"
        )
        out.append(new_incident(
            "first_comment_failing", f"first_comment_failing:{row['id']}",
            f"first_comment_failing_{row['id']}.json", now_iso, detail=detail,
            platform=row["platform"], project=row["project_name"],
        ))  # fmt: skip
    return out


def day_reel_hour_split_rows(config: Any, now: datetime, now_iso: str) -> List[Dict[str, Any]]:
    """Rule 25: one row per queued day reel whose YouTube slot hour another Short holds."""
    from ..publishing.dispatch import youtube_hour_held  # noqa: PLC0415
    from ..publishing.queue import TERMINAL_STATUSES  # noqa: PLC0415

    marks = ",".join("?" * len(TERMINAL_STATUSES))  # placeholders only, never values
    rows = _read_queue(
        config,
        "SELECT id, project_name, scheduled_at FROM deliveries WHERE shadow=0 "  # noqa: S608
        f"AND platform='youtube' AND project_name LIKE 'day-reel-%' AND status NOT IN ({marks}) "
        "AND status <> 'uploaded' AND scheduled_at IS NOT NULL",
        TERMINAL_STATUSES,
    )
    out = []
    for row in rows:
        holder = youtube_hour_held(config, row["id"], row["scheduled_at"], now)
        if holder is None:
            continue
        detail = (
            f"day reel {row['project_name']}: its YouTube Short is booked for "
            f"{row['scheduled_at']}, but {holder} already holds that hour on YouTube, so the "
            "drain will post it an hour or more after its Facebook and Instagram reels. "
            "Move the reel to an hour free on YouTube to keep the three together."
        )
        out.append(new_incident(
            "day_reel_hour_split", f"day_reel_hour_split:{row['project_name']}",
            f"day_reel_hour_split_{row['id']}.json", now_iso, detail=detail,
            project=row["project_name"],
        ))  # fmt: skip
    return out


def _accounting_rows(
    config: Any, rows: List[Any], now_iso: str, notes: List[str]
) -> Tuple[Dict[str, List[Dict[str, Any]]], List[str]]:
    """Rules 10 and 11 (and the exclusions file's own contract), for a readable manifest.

    Returns ``(found, held)``. A rule that could not be evaluated sets no key in ``found`` (so
    its open incidents stay open); ``held`` lists the folders (comparison form) rule 11 could not
    list, whose open ``backlog_unlisted_footage`` incidents stay live too: an unreadable input
    must not close an incident (D: offline then back must not re-open and re-notify it)."""
    from ..paths import drive_backlog_excluded_path
    from . import accounting

    found: Dict[str, List[Dict[str, Any]]] = {}
    held: List[str] = []
    try:
        entries, problems = accounting.load_exclusions(drive_backlog_excluded_path(), rows)
        found["backlog_exclusion_invalid"] = accounting.exclusion_problem_incidents(
            problems, now_iso
        )
    except Exception as exc:  # noqa: BLE001 -- a broken rule is reported, never fatal
        notes.append(f"rules 10 and 11 not evaluated: {type(exc).__name__}: {exc}")
        return found, held
    if any(p["entry"] is None for p in problems):
        notes.append(
            "drive_backlog_excluded.yaml unreadable or not a list: rules 10 and 11 not evaluated"
        )
        return found, held
    try:
        found["backlog_unlisted_footage"] = accounting.unlisted_footage_incidents(
            rows,
            entries,
            now_iso,
            notes,
            held,
            [src for p in problems for src in p.get("sources", ())],
        )
    except Exception as exc:  # noqa: BLE001
        notes.append(f"rule 11 not evaluated: {type(exc).__name__}: {exc}")
    storage = Path(config.seo.storage_path)
    if not storage.is_absolute():
        notes.append(
            f"seo.storage_path is relative ({config.seo.storage_path!r}); rule 10 not evaluated"
        )
        return found, held
    try:
        from ..pipeline.seo_slots import STORE_FILENAME, waypost_cadence

        store_path = storage / STORE_FILENAME
        if not store_path.exists():
            notes.append("schedule.sqlite3 absent: rule 10 (backlog_store_orphan) not evaluated")
            return found, held
        cad = waypost_cadence(config)
        projects = accounting.store_projects(store_path, cad.tz, cad.regions, notes)
        if projects is not None:
            found["backlog_store_orphan"] = accounting.store_orphan_incidents(
                projects, rows, entries, now_iso
            )
    except Exception as exc:  # noqa: BLE001
        notes.append(f"rule 10 not evaluated: {type(exc).__name__}: {exc}")
    return found, held


def _blackout(notes: List[str]) -> Tuple[Any, ...]:
    """The current brand's ``policy.blackout`` dates (no Shorts by design), or none (noted)."""
    try:
        from ..console.settings import current_brand  # noqa: PLC0415
        from ..publishing.brand_policy import load_brand_policy  # noqa: PLC0415

        return tuple(load_brand_policy(current_brand()).blackout)
    except Exception as exc:  # noqa: BLE001 -- an unreadable policy skips no day
        notes.append(f"rule 15: blackout dates not read ({type(exc).__name__}: {exc})")
        return ()


def _default_youtube() -> Any:
    from ..pipeline.drive_phases.youtube_uploader import YouTubeUploader  # noqa: PLC0415

    return YouTubeUploader()


def _lf_schedule_rows(
    config: Any,
    ledger_path: Optional[Path],
    now: datetime,
    now_iso: str,
    notes: List[str],
    youtube_fn: Optional[Callable[[], Any]],
) -> Optional[List[Dict[str, Any]]]:
    """Rule 18 (``lf_schedule``), or ``None`` (noted) when it could not run in full."""
    try:
        from ..pipeline.content_ledger import ContentLedger
        from ..pipeline.drive_phases.youtube_uploader import youtube_auth_refused
        from ..pipeline.seo_slots import Occupancy, waypost_cadence

        bookings = Occupancy(ContentLedger.load(ledger_path), cadence=waypost_cadence(config))
        bookings = bookings.bookings()
    except Exception as exc:  # noqa: BLE001 -- a broken rule is reported, never fatal
        notes.append(f"rule 18 not evaluated: {type(exc).__name__}: {exc}")
        return None
    try:
        rows, _healed = lf_schedule.slot_rows(
            bookings, _LazyYouTube(youtube_fn or _default_youtube), now, now_iso, notes
        )
    except Exception as exc:  # noqa: BLE001
        why = "YouTube refused the access token" if youtube_auth_refused(exc) else str(exc)
        notes.append(f"rule 18 not evaluated: {type(exc).__name__}: {why}")
        return None
    return rows


class _LazyYouTube:
    """Opens the YouTube client on first use, so a window with no booked video never
    loads credentials."""

    def __init__(self, factory: Callable[[], Any]):
        self._factory, self._yt = factory, None

    def __getattr__(self, name: str) -> Any:
        if self._yt is None:
            self._yt = self._factory()
        return getattr(self._yt, name)


def _cadence_rows(
    config: Any,
    ledger_path: Optional[Path],
    now: datetime,
    now_iso: str,
    notes: List[str],
    youtube_fn: Optional[Callable[[], Any]] = None,
):
    """Rules 2, 4, 7, 8, 15, 16, 17 and 18. ``found`` maps kind -> rows, only for a rule that actually ran."""
    found: Dict[str, List[Dict[str, Any]]] = {}
    storage = Path(config.seo.storage_path)
    if not storage.is_absolute():
        notes.append(
            f"seo.storage_path is relative ({config.seo.storage_path!r}); rules 2 and 4 not evaluated"
        )
        return found
    try:
        from seo_manager.scheduling.store import ScheduleStore

        from ..pipeline.content_ledger import ContentLedger
        from ..pipeline.schedule_report import build_schedule_report
        from ..pipeline.seo_slots import STORE_FILENAME, waypost_cadence

        store_path = storage / STORE_FILENAME
        if store_path.exists():
            cad = waypost_cadence(config)
            store = ScheduleStore(store_path, cad.tz, cad.regions)
            ready = {r: store.ready_depth(r) for r in sorted(cad.regions)}
            report = build_schedule_report(ContentLedger.load(ledger_path), config, after=now)
            found["lf_slot_unbooked"] = cadence.unbooked_slots(report, ready, now, now_iso)
            found["lf_slot_uncovered"] = cadence.uncovered_slots(
                report, ready, _next_drives(store, sorted(cad.regions), notes), now, now_iso
            )
        else:
            notes.append("schedule.sqlite3 absent: no readiness signal, rule 2 not evaluated")
    except Exception as exc:  # noqa: BLE001 -- a broken rule is reported, never fatal to the others
        notes.append(f"rule 2 not evaluated: {type(exc).__name__}: {exc}")
    scheduled = _lf_schedule_rows(config, ledger_path, now, now_iso, notes, youtube_fn)
    if scheduled is not None:
        found[lf_schedule.KIND] = scheduled
    db = storage / "social_queue.sqlite3"
    if db.exists():
        try:
            row = cadence.queue_stalled(db, now, now_iso)
            found["queue_stalled"] = [row] if row else []
        except Exception as exc:  # noqa: BLE001
            notes.append(f"rule 4 not evaluated: {type(exc).__name__}: {exc}")
        try:
            found["queued_short_refused"] = queued_short_refused_incidents(db, now, now_iso, notes)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"rule 7 not evaluated: {type(exc).__name__}: {exc}")
        try:
            found["delivery_failed_permanent"] = failed_permanent_incidents(db, now, now_iso, notes)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"rule 8 not evaluated: {type(exc).__name__}: {exc}")
        try:
            found["social_queue_gap"] = cadence.queue_gaps(db, now, now_iso, _blackout(notes))
        except Exception as exc:  # noqa: BLE001
            notes.append(f"rule 15 not evaluated: {type(exc).__name__}: {exc}")
        try:
            found["platform_auth_blocked"] = auth_blocked_incidents(db, now_iso)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"rule 16 not evaluated: {type(exc).__name__}: {exc}")
        try:
            from ..publishing.queue_repair import config_stages_dir_for

            found["queued_short_stages_gone"] = stages_gone_incidents(
                db, config_stages_dir_for(config), now_iso
            )
        except Exception as exc:  # noqa: BLE001
            notes.append(f"rule 17 not evaluated: {type(exc).__name__}: {exc}")
    else:
        notes.append("social_queue.sqlite3 absent: rule 4 not evaluated")
    return found


def install_state_path(incidents_dir: Path) -> Path:
    """Rule 14's one piece of state, beside the incidents dir: when the pending install was
    first seen (not an incident: never listed or pushed)."""
    return incidents_dir.parent / f"{incidents_dir.name}.install_pending.json"


def default_versions(code_root: Path) -> Tuple[Optional[str], Optional[str]]:
    """``(installed, pinned)``: the version in the code root's service venv and the one its
    ``pyproject.toml`` pins, each ``None`` when it cannot be read (heal's own probes)."""
    from . import heal, retry_policy  # noqa: PLC0415

    python = retry_policy.service_python(code_root)
    return retry_policy.default_installed_version(python), heal.default_pinned_version(code_root)


def default_running(code_root: Path) -> Tuple[Optional[str], Optional[str]]:
    """``(version, interpreter)`` of the venv the services actually run
    (``retry_policy.running_python``); ``(None, None)`` when there is none to read."""
    from . import retry_policy  # noqa: PLC0415

    python = retry_policy.running_python(code_root)
    return (retry_policy.default_installed_version(python), python) if python else (None, None)


def pinned_at(code_root: Path) -> Optional[datetime]:
    """When the pin landed: the code root's ``pyproject.toml`` mtime, else ``None``."""
    from . import heal  # noqa: PLC0415

    try:
        mtime = (Path(code_root) / heal.SERVICE_DIR / "pyproject.toml").stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(mtime, timezone.utc)


def install_deferred_rows(
    versions: Tuple[Optional[str], Optional[str]],
    state_path: Path,
    now: datetime,
    now_iso: str,
    notes: List[str],
    *,
    since_pin: Optional[datetime] = None,
    running: Tuple[Optional[str], Optional[str]] = (None, None),
) -> Optional[List[Dict[str, Any]]]:
    """Rule 14, or ``None`` (noted) when either version is unknown: that proves nothing, so an
    open incident stays open. The published venv (``installed``) AND the venv the services run
    (``running``: ``(version, interpreter)``, ``.venv``; skipped when unknown) must both hold the
    pin; then the clock clears and the row closes. The clock runs from the earlier of the first
    check that saw the gap and ``since_pin`` (when the pin landed)."""
    installed, pinned = versions
    running_version, venv = running
    if not installed or not pinned:
        notes.append(
            "rule 14 (install_deferred) not evaluated: installed or pinned version unknown"
        )
        return None
    if installed == pinned and running_version in (None, pinned):
        state_path.unlink(missing_ok=True)
        return []
    try:
        since = _when(json.loads(state_path.read_text())["since"])
    except (OSError, ValueError, KeyError, TypeError):
        since = None
    if since is None or since > now:
        since = now
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({"since": now_iso}) + "\n")
    if since_pin is not None and since_pin < since:
        since = since_pin
    if now - since < timedelta(minutes=INSTALL_DEFERRED_AFTER_MIN):
        return []
    return [
        new_incident(
            "install_deferred", "install_deferred", "install_deferred.json", now_iso,
            installed_version=installed, pinned_version=pinned,
            pending_since=utc_iso(since.timestamp()), running_version=running_version, venv=venv,
        )
    ]  # fmt: skip


def stalled_job_rows(jobs_dir: Path, now_iso: str) -> List[Dict[str, Any]]:
    """Rule 19: one ``job_stalled`` row per job whose ``jobwatch.json`` says ``stalled`` while its
    own ``job.json`` records no end (a stale observation of a finished job is not a stall)."""
    rows: List[Dict[str, Any]] = []
    try:
        dirs = sorted(p for p in Path(jobs_dir).iterdir() if p.is_dir())
    except OSError:
        return rows
    for job_dir in dirs:
        try:
            seen = json.loads((job_dir / JOBWATCH_FILE).read_text())
            record = json.loads((job_dir / "job.json").read_text())
        except (OSError, ValueError):
            continue
        if (
            not isinstance(seen, dict)
            or not isinstance(record, dict)
            or seen.get("state") != "stalled"
        ):
            continue
        if ((record.get("result") or {}).get("state")) in _TERMINAL_JOB_STATES:
            continue
        run_id = str(record.get("run_id") or job_dir.name)
        changed = seen.get("progress_changed_at")
        since = utc_iso(float(changed)) if isinstance(changed, (int, float)) else "unknown"
        rows.append(
            new_incident(
                "job_stalled", f"job_stalled:{run_id}", f"job_stalled_{run_id}.json", now_iso,
                run_id=run_id, name=str(record.get("name") or run_id), stalled_since=since,
                log=str(job_dir / "output.log"),
            )
        )  # fmt: skip
    return rows


def hold_markers(stages_root: Optional[Path], recipes: List[str]) -> List[Path]:
    """Every operator hold on file: the global ``publish-hold``, the ``no-auto-resume`` beside
    each given recipe (the failed drives health knows), and every one at
    ``<root>/<project>/[<project>/]_stages/`` under ``operator_hold.hold_roots`` (holds on drives
    that never failed). Two depths, not ``**``: a stage tree holds many thousand files."""
    from .. import operator_hold as ph  # noqa: PLC0415
    from . import resume  # noqa: PLC0415

    found: List[Path] = []

    def add(path: Path) -> None:
        if path.is_file() and path not in found:
            found.append(path)

    add(ph.global_hold_path())
    for recipe in recipes:
        add(Path(recipe).parent / resume.HOLD_NAME)
    for root in ph.hold_roots(stages_root):
        for pattern in (f"*/_stages/{resume.HOLD_NAME}", f"*/*/_stages/{resume.HOLD_NAME}"):
            for marker in sorted(Path(root).glob(pattern)):
                if resume.SUPERSEDED_DIR not in marker.relative_to(root).parts:
                    add(marker)
    return found


def stale_hold_rows(markers: List[Path], now: datetime, now_iso: str) -> List[Dict[str, Any]]:
    """Rule 20: one ``operator_hold_stale`` row per hold older than ``HOLD_STALE_AFTER_H``
    (its mtime: when the operator, or backlog's give-up, wrote it)."""
    from .. import operator_hold as ph  # noqa: PLC0415
    from .store import safe_name  # noqa: PLC0415

    rows: List[Dict[str, Any]] = []
    for marker in markers:
        try:
            held_at = datetime.fromtimestamp(marker.stat().st_mtime, timezone.utc)
            note = marker.read_text(encoding="utf-8", errors="replace").strip() or "(empty)"
        except OSError:
            continue
        if now - held_at < timedelta(hours=HOLD_STALE_AFTER_H):
            continue
        is_global = marker == ph.global_hold_path()
        drive = None if is_global else marker.parent.parent.name
        rows.append(
            new_incident(
                "operator_hold_stale", f"operator_hold_stale:{marker}",
                f"operator_hold_stale_{safe_name(str(marker))}.json", now_iso,
                drive=drive, marker=str(marker), held_since=utc_iso(held_at.timestamp()),
                note=note.splitlines()[0][:200],
            )
        )  # fmt: skip
    return rows


def brand_time_zone_rows(now_iso: str) -> List[Dict[str, Any]]:
    """Rule 21: one ``brand_time_zone_missing`` row when the brand's ``brand.yaml`` (the host
    overlay first, ``brand_policy.brand_dir``) names no known zone or cannot be read."""
    from ..publishing import brand_policy  # noqa: PLC0415

    path = brand_policy.brand_dir(brand_policy.BRAND_SLUG) / "brand.yaml"
    try:
        brand_policy.require_brand_time_zone(path)
    except Exception as exc:  # noqa: BLE001 -- whatever stops the zone being read is the finding
        return [
            new_incident(
                "brand_time_zone_missing", "brand_time_zone_missing",
                "brand_time_zone_missing.json", now_iso, brand_yaml=str(path),
                why=f"{type(exc).__name__}: {exc}",
            )
        ]  # fmt: skip
    return []


#: Runs IN the reels interpreter: ``day_reels.flag_render_problem``'s answer as JSON, last line.
_FLAG_PROBE = (
    "import json\n"
    "from gomoveshift.publishing.day_reels import flag_render_problem\n"
    "print(json.dumps({'why': flag_render_problem()}))\n"
)
FLAG_PROBE_TIMEOUT_S = 60


def reels_python(code_root: Path) -> Tuple[str, str]:
    """``(interpreter, where it came from)`` for the one that draws day reels
    (``retry_policy.reels_python``, the one place a health module picks an interpreter)."""
    from . import retry_policy  # noqa: PLC0415

    return retry_policy.reels_python(code_root)


def flag_problem(python: str, code_root: Path) -> Optional[str]:
    """What stops ``python`` drawing a day reel's flag, or None: ``day_reels.flag_render_problem``
    run IN that interpreter, from the code root, since its Pillow and install may not be those of
    the interpreter running the check. A probe that cannot start, fails, times out or answers
    nothing readable is the problem too: a reel could not draw its card there either."""
    import subprocess  # noqa: PLC0415

    try:
        done = subprocess.run(  # noqa: S603 -- the reels interpreter, fixed code
            [python, "-c", _FLAG_PROBE],
            cwd=str(code_root),
            capture_output=True,
            text=True,
            timeout=FLAG_PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"the flag check could not run in {python} ({type(exc).__name__}: {exc})"
    lines = (done.stdout or "").strip().splitlines()
    if done.returncode != 0:
        tail = ((done.stderr or "").strip().splitlines() or lines or [""])[-1][:300]
        return f"the flag check failed in {python} (exit {done.returncode}: {tail})"
    try:
        why = json.loads(lines[-1])["why"]
    except (IndexError, ValueError, KeyError, TypeError):
        return f"the flag check in {python} answered nothing readable"
    if why is None:
        return None
    return str(why) or f"the flag check in {python} answered an empty reason"


def reel_flag_rows(now_iso: str, code_root: Path) -> List[Dict[str, Any]]:
    """Rule 22: one ``reel_flag_cannot_render`` row when the interpreter that draws day reels
    (:func:`reels_python`) cannot draw a flag; the row names that interpreter and why."""
    python, python_from = reels_python(code_root)
    why = flag_problem(python, code_root)
    if why is None:
        return []
    return [
        new_incident(
            "reel_flag_cannot_render", "reel_flag_cannot_render", "reel_flag_cannot_render.json",
            now_iso, why=why, python=python, python_from=python_from,
        )
    ]  # fmt: skip


def _bad_run_rows(
    config: Any, tracking_root: Optional[Path], now: datetime, now_iso: str, notes: List[str]
) -> Optional[List[Dict[str, Any]]]:
    """Rule 9, or ``None`` (noted) when it could not run: an unreadable record proves nothing
    either way, so it must not close an open incident."""
    storage = Path(config.seo.storage_path)
    if not storage.is_absolute():
        notes.append("seo.storage_path is relative; rule 9 (short_bad_run) not evaluated")
        return None
    try:
        from .bad_run import bad_run_rows

        return bad_run_rows(storage, tracking_root, now.date(), now_iso)
    except Exception as exc:  # noqa: BLE001 -- a broken rule is reported, never fatal
        notes.append(f"rule 9 (short_bad_run) not evaluated: {type(exc).__name__}: {exc}")
        return None


def _seo_feedback_rows(
    config: Any,
    incidents_dir: Path,
    tracking_root: Optional[Path],
    now: datetime,
    now_iso: str,
    notes: List[str],
    open_rows: Mapping[str, Dict[str, Any]] = {},
) -> Tuple[Optional[List[Dict[str, Any]]], List[str]]:
    """Rule 13 (``seo_feedback_stale``): ``(rows, held)``. ``rows`` is ``None`` (noted) when no
    condition could run. ``held`` lists key prefixes (a condition's, or one row's) whose input
    could not be read: their open incidents stay live, never closed by an unreadable source.
    A missing decisions file or sync run record is that condition's finding only and holds nothing."""
    from . import seo_feedback as sf  # noqa: PLC0415

    storage = Path(config.seo.storage_path)
    if not storage.is_absolute():
        notes.append("seo.storage_path is relative; rule 13 (seo_feedback_stale) not evaluated")
        return None, []
    rows: List[Dict[str, Any]] = []
    held: List[str] = []
    try:
        rows += sf.decisions_incidents(storage, now, now_iso)
    except Exception as exc:  # noqa: BLE001 -- a broken rule is reported, never fatal
        notes.append(f"seo_feedback_stale decisions not evaluated: {type(exc).__name__}: {exc}")
        held.append(sf.KEY_DECISIONS)
    try:
        from .short_text_sync import run_record_path  # noqa: PLC0415

        rows += sf.sync_incidents(run_record_path(incidents_dir), now, now_iso)
    except Exception as exc:  # noqa: BLE001
        notes.append(f"seo_feedback_stale sync not evaluated: {type(exc).__name__}: {exc}")
        held.append(sf.KEY_SYNC)
    try:
        from ..tracking.store import TrackingStore  # noqa: PLC0415

        store = TrackingStore(tracking_root)
        records = [store.load(p) for p in store.list_projects()]
        metric_rows = sf.metrics_incidents(records, now.date(), now_iso)
        rows += metric_rows
        prior = open_rows.get(sf.KEY_METRICS)
        if prior is not None:
            # A Short past the lookback cannot be in the current row, so a listed one that is
            # now past it was dropped by ageing (the refresh removes it: said once).
            aged = sf.aged_out_count(records, now.date(), prior.get("shorts") or [])
            if aged:
                notes.append(
                    f"seo_feedback_stale metrics: {aged} listed Short(s) aged out of the "
                    f"{sf.METRICS_LOOKBACK_DAYS}-day lookback still missing metrics (not a fix)"
                )
    except Exception as exc:  # noqa: BLE001
        notes.append(f"seo_feedback_stale metrics not evaluated: {type(exc).__name__}: {exc}")
        held.append(sf.KEY_METRICS)
    return rows, held


def _reconcile_publishes(config: Any, jobs_dir: Path, notes: List[str]) -> List[Dict[str, str]]:
    """Close the Waypost claims of finished ``health publish`` jobs (idempotent)."""
    if not Path(config.seo.storage_path).is_absolute():
        return []
    try:
        from .publish import open_schedule_store, reconcile_publishes

        store, _cad = open_schedule_store(config)
        return reconcile_publishes(store, jobs_dir) if store else []
    except Exception as exc:  # noqa: BLE001 -- a broken reconcile is reported, never fatal
        notes.append(f"publish reconcile not run: {type(exc).__name__}: {exc}")
        return []


def _default_stamp(config: Any, code_root: Path) -> Callable[[Dict[str, Any]], Dict[str, Any]]:
    from . import retry_policy  # noqa: PLC0415

    return lambda row: retry_policy.failure_stamp(
        row, python=retry_policy.service_python(code_root), config=config
    )


def run_check(
    config: Any,
    *,
    incidents_dir: Path,
    jobs_dir: Path,
    code_root: Path,
    staging_sha: Optional[str] = None,
    ledger_path: Optional[Path] = None,
    tracking_root: Optional[Path] = None,
    now: Optional[datetime] = None,
    notify_fn: Optional[Callable[[str, Dict[str, Any], str], bool]] = None,
    stamp_fn: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    versions_fn: Optional[Callable[[], Tuple[Optional[str], Optional[str]]]] = None,
    running_fn: Optional[Callable[[], Tuple[Optional[str], Optional[str]]]] = None,
    youtube_fn: Optional[Callable[[], Any]] = None,
    stages_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """Returns ``{"incidents": open rows, "new": keys written, "pushed": keys pushed,
    "resolved": keys closed, "unreadable": int, "publish_reconciled": [claims closed], "notes": [str]}``. Never raises on bad input."""
    if notify_fn is None:
        from ..console.notify import notify as notify_fn  # noqa: PLC0415
    now = now or datetime.now(timezone.utc)
    now_iso = utc_iso(now.timestamp())
    notes: List[str] = []
    existing, bad_rows = load_all(incidents_dir)
    by_key = {r["key"]: r for r in existing}
    sha = staging_sha or code_sha(code_root)

    drive_rows, succeeded, bad_jobs = drives.detect(jobs_dir, sha, now_iso)
    # The fingerprint a failure is FILED under: heal retries by it, so it is taken here, at
    # detection, never by heal at a later tick on newer code. Rows already on file keep theirs
    # (or none: a legacy row, which heal treats as never fingerprinted).
    for new_row in (r for r in drive_rows if r["key"] not in by_key):
        new_row["failure_fingerprint"] = (stamp_fn or _default_stamp(config, code_root))(new_row)
    reconciled = _reconcile_publishes(config, jobs_dir, notes)
    found = {
        "drive_failed": drive_rows,
        **_cadence_rows(config, ledger_path, now, now_iso, notes, youtube_fn),
    }
    versions: Tuple[Optional[str], Optional[str]] = (None, None)
    try:
        versions = (versions_fn or (lambda: default_versions(code_root)))()
        deferred = install_deferred_rows(
            versions, install_state_path(incidents_dir), now, now_iso, notes,
            since_pin=pinned_at(code_root),
            running=(running_fn or (lambda: default_running(code_root)))(),
        )  # fmt: skip
    except Exception as exc:  # noqa: BLE001 -- a broken rule is reported, never fatal
        notes.append(f"rule 14 (install_deferred) not evaluated: {type(exc).__name__}: {exc}")
        deferred = None
    if deferred is not None:
        found["install_deferred"] = deferred
    try:
        from .. import release_guard  # noqa: PLC0415

        behind = release_guard.release_behind_rows(
            versions[0] if versions else None, now, now_iso, notes
        )
    except Exception as exc:  # noqa: BLE001 -- a broken rule is reported, never fatal
        notes.append(f"rule release_behind not evaluated: {type(exc).__name__}: {exc}")
        behind = None
    if behind is not None:
        found["release_behind"] = behind
    held_dirs: List[str] = []
    backlog_rows = _backlog_rows(notes)
    if backlog_rows is not None:
        found["placeless_label_unverifiable"] = placeless_label_incidents(backlog_rows, now_iso)
        accounted, held_dirs = _accounting_rows(config, backlog_rows, now_iso, notes)
        found.update(accounted)

    bad_run = _bad_run_rows(config, tracking_root, now, now_iso, notes)
    if bad_run is not None:
        found["short_bad_run"] = bad_run

    seo_rows, seo_held = _seo_feedback_rows(
        config,
        incidents_dir,
        tracking_root,
        now,
        now_iso,
        notes,
        {r["key"]: r for r in existing if not r.get("resolved_at")},
    )
    if seo_rows is not None:
        found["seo_feedback_stale"] = seo_rows

    live_drives = {r["key"]: r for r in drive_rows}
    open_drives = [
        r
        for r in existing
        if r.get("kind") == "drive_failed"
        and not r.get("resolved_at")
        and r["key"] in live_drives
        and r.get("job_name") not in succeeded
    ]
    seen = {r["key"] for r in open_drives}
    open_drives += [r for k, r in live_drives.items() if k not in seen and k not in by_key]
    found["failure_unattended"] = unattended_incidents(open_drives, now, now_iso, notes)
    found["job_stalled"] = stalled_job_rows(jobs_dir, now_iso)
    try:
        recipes = [str(r["resume_recipe"]) for r in open_drives if r.get("resume_recipe")]
        found["operator_hold_stale"] = stale_hold_rows(
            hold_markers(stages_root, recipes), now, now_iso
        )
    except Exception as exc:  # noqa: BLE001 -- a broken rule is reported, never fatal
        notes.append(f"rule 20 (operator_hold_stale) not evaluated: {type(exc).__name__}: {exc}")
    found["brand_time_zone_missing"] = brand_time_zone_rows(now_iso)
    if Path(str(config.seo.storage_path)).is_absolute():
        try:
            found["dispatch_stalled"] = dispatch_stalled_rows(config, now, now_iso)
        except Exception as exc:  # noqa: BLE001 -- a broken rule is reported, never fatal
            notes.append(f"rule 23 (dispatch_stalled) not evaluated: {type(exc).__name__}: {exc}")
    else:
        notes.append("seo.storage_path is relative; rule 23 (dispatch_stalled) not evaluated")
    if Path(str(config.seo.storage_path)).is_absolute():
        for number, kind, rule in (
            (24, "first_comment_failing", first_comment_failing_rows),
            (25, "day_reel_hour_split", day_reel_hour_split_rows),
        ):
            try:
                found[kind] = rule(config, now, now_iso)
            except Exception as exc:  # noqa: BLE001 -- a broken rule is reported, never fatal
                notes.append(f"rule {number} ({kind}) not evaluated: {type(exc).__name__}: {exc}")
    try:
        found["reel_flag_cannot_render"] = reel_flag_rows(now_iso, code_root)
    except Exception as exc:  # noqa: BLE001 -- a broken rule is reported, never fatal
        notes.append(
            f"rule 22 (reel_flag_cannot_render) not evaluated: {type(exc).__name__}: {exc}"
        )

    resolved: List[str] = []
    new: List[str] = []
    live_keys = {r["key"] for rows in found.values() for r in rows}
    for row in existing:
        if row.get("resolved_at"):
            continue
        kind = row.get("kind")
        gone = kind in found and row["key"] not in live_keys
        if kind == "backlog_exclusion_invalid" and "backlog_exclusion_invalid:file" in live_keys:
            gone = False  # unreadable file: the per-entry findings could not be re-judged
        if kind == "backlog_unlisted_footage" and held_dirs:
            from .accounting import norm  # noqa: PLC0415

            gone = gone and norm(str(row.get("directory", ""))) not in held_dirs
        if kind == "seo_feedback_stale" and any(
            row["key"] == p or row["key"].startswith(p + ":") for p in seo_held
        ):
            gone = False  # that condition's input was unreadable: it could not be re-judged
        if kind == "drive_failed" and row.get("job_name") in succeeded:
            gone = True
        if gone:
            row["resolved_at"] = now_iso
            write_row(incidents_dir, row)
            resolved.append(row["key"])
    for rows in found.values():
        for row in rows:
            prior = by_key.get(row["key"])
            if prior is not None and not prior.get("resolved_at"):
                # Already on file: keeps its pushed state and resume_attempts, but takes the
                # recipe and log an older reader missed, so heal can reach the drive.
                fill = {k: row[k] for k in _BACKFILL if row.get(k) and not prior.get(k)}
                if row["kind"] == "seo_feedback_stale":
                    # A grouped row's count and listing move: refresh them, never `pushed`.
                    fill.update(
                        {k: row[k] for k in _REFRESH if k in row and row[k] != prior.get(k)}
                    )
                if fill:
                    prior.update(fill)
                    write_row(incidents_dir, prior)
                continue
            if prior is not None and prior.get("resolution_reason"):
                # ``health heal`` closed it with a recorded reason (a recipe-less publish/heal
                # job that is never resumable); re-filing it from the same failed job would
                # undo that closure every tick.
                continue
            write_row(incidents_dir, row)
            by_key[row["key"]] = row
            new.append(row["key"])

    pushed: List[str] = []
    open_rows = [r for r in by_key.values() if not r.get("resolved_at")]
    unpushed = [r for r in open_rows if not r.get("pushed")]
    footage = sorted(
        (r for r in unpushed if r["kind"] == "backlog_unlisted_footage"), key=lambda r: r["key"]
    )
    if len(footage) > 1:  # one push per tick, not one per file: each row keeps its own key
        if (
            notify_fn(
                _EVENTS["backlog_unlisted_footage"], {"count": len(footage)}, _footage_line(footage)
            )
            is not False
        ):
            for row in footage:
                row["pushed"] = True
                row["pushed_at"] = now_iso
                write_row(incidents_dir, row)
                pushed.append(row["key"])
        grouped = {r["key"] for r in footage}
    else:
        grouped = set()
    for row in open_rows:
        if row.get("pushed") or row["key"] in grouped or row["kind"] in _SYNC_OWNED:
            continue
        event = _EVENTS.get(row["kind"], "health_incident")
        if notify_fn(event, {"incident": row["key"]}, _line(row)) is False:
            continue  # attempted and failed: stay unrecorded, the next pass retries
        row["pushed"] = True
        row["pushed_at"] = now_iso
        write_row(incidents_dir, row)
        pushed.append(row["key"])
    return {
        "incidents": sorted(open_rows, key=lambda r: r["key"]),
        "new": new,
        "pushed": pushed,
        "resolved": resolved,
        "unreadable": bad_rows + bad_jobs,
        "publish_reconciled": reconciled,
        "notes": notes,
    }
