"""Handler for ``gomoveshift dispatch-queue``.

Drains the social publishing delivery queue: builds the platform handler
registry (``publishing/handlers.build_handlers``) and hands it to
``publishing/dispatch.drain_queue``. This is the command a scheduled drain
(a cron job or timer) invokes.

Dry-run by default, matching ``publish-journal``: without ``--apply`` this
reports what WOULD be drained and calls no platform API. Nothing is
published unless ``--apply`` is passed.

Only platforms actually routed ``first_party`` get a handler. A queued row
for a platform with no handler is left alone and counted as
``skipped_no_handler`` — never failed — because a route flipped back to
``metricool`` must not destroy deliveries that were already spooled.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Optional, Tuple

from ...config import ConfigError
from ...console import notify
from ...console.settings import console_data_dir
from ...paths import gms_output_dir
from ...publishing import platform_limits, queue_time
from ...publishing.dispatch import (
    PRIVACY_ATTESTATION_GLOB,
    PermanentDeliveryError,
    TransientMediaError,
    bind_owner_reviews,
    drain_queue,
    merge_privacy_attestations,
    plan_media_sha256s,
    reconcile_awaiting_ig,
    reconcile_awaiting_manual,
)
from ...publishing.dispatch_heartbeat import write_heartbeat
from ...publishing.enqueue_from_plan import backfill_first_comment_text
from ...publishing.handlers import build_handlers, resolve_tiktok_mode
from ...publishing.media_fingerprint import MediaVerificationError, verify_media
from ...publishing.meta_comments import drain_meta_first_comments
from ...publishing.models import ShortPublishRecord
from ...publishing.photo_adapter import PhotoPermanentError
from ...publishing.photo_image_url import PhotoImageUrlError, image_url_for_media_path
from ...publishing.place_label_gate import row_place_label_check
from ...publishing.plan_io import PublishPlanFormatError, load_publish_plan, resolve_plan_path
from ...publishing.queue import (
    TERMINAL_STATUSES,
    is_auth_blocked,
    is_platform_paused,
    open_queue_db,
    pause_for_auth,
)
from ...publishing.tiktok_pack import reconcile_packed, resolve_pack_dir, sweep_queued
from ...publishing.tiktok_rendition import ensure_h264_rendition, ensure_instagram_rendition
from ...publishing.youtube_adapter import confirm_scheduled_live, recheck_published_videos
from ...publishing.youtube_comments import drain_first_comments
from .pub_status import VALIDATE_COMMAND, gating_problems, record_ignore_validate

logger = logging.getLogger(__name__)

#: Bound parameters rather than an interpolated list: the summary counts below
#: must follow ``TERMINAL_STATUSES`` (``publishing/queue.py``) rather than keep
#: their own copy, or a status added there reads as still-pending here.
_TERMINAL_PLACEHOLDERS = ", ".join("?" for _ in TERMINAL_STATUSES)


class SidecarRecordLoader:
    """``(project_name, short_index) -> ShortPublishRecord``, backed by the
    Phase D sidecars.

    The queue row carries only ``(project_name, short_index, platform,
    plan_hash)``, so the full record has to come back from the sidecar that
    produced it. Sidecars are loaded lazily and cached per project: one
    drain pass usually covers many shorts of the same project, and re-reading
    and re-parsing the file per delivery would be pure waste.

    A run's sidecar lives in the run's OWN output dir
    (``phase_d._emit_publish_plan_sidecar``), not in a single flat
    directory, and a queue holding deliveries from two different runs (or
    drives) can't be served by one ``--sidecar-dir``. ``queue.enqueue``
    records each row's own ``sidecar_path``, so when ``conn`` is given this
    loader prefers that recorded path and falls back to the
    ``sidecar_dir``/``<project>_publish_plan.json`` convention only when the
    column is ``NULL`` (a row enqueued before this existed)."""

    def __init__(self, sidecar_dir: Path, conn=None):
        self._dir = Path(sidecar_dir)
        self._conn = conn
        self._cache: Dict[str, Dict[int, ShortPublishRecord]] = {}

    def _resolve_path(self, project_name: str) -> Path:
        if self._conn is not None:
            # Newest enqueue wins. Records are cached per project, so if the
            # same project is re-run and re-enqueued while the earlier run's
            # rows are still non-terminal, both sidecars are live and this
            # picks one for all of them -- the most recent, rather than
            # whichever the query happened to return first. Resolving
            # strictly per delivery would need plan_hash threaded through the
            # loader's (project, short_index) interface; noted rather than
            # done, because the drain is idempotent per row and a stale
            # record surfaces as a plan_hash mismatch, not a wrong upload.
            row = self._conn.execute(
                "SELECT sidecar_path FROM deliveries "
                "WHERE project_name=? AND sidecar_path IS NOT NULL "
                "ORDER BY id DESC LIMIT 1",
                (project_name,),
            ).fetchone()
            if row is not None:
                return Path(row["sidecar_path"])
        return self._dir / f"{project_name}_publish_plan.json"

    def _project(self, project_name: str) -> Dict[int, ShortPublishRecord]:
        if project_name not in self._cache:
            path = self._resolve_path(project_name)
            if not path.exists():
                # Since the sidecar path is recorded per row, the sidecar now
                # lives on the RUN's drive alongside the media and shares its
                # offline exposure. An absent file is a filesystem condition,
                # not a bad delivery, so it must not be counted toward
                # max_attempts any more than missing media is.
                raise TransientMediaError(f"publish plan sidecar not readable: {path}")
            plan = load_publish_plan(path)
            self._cache[project_name] = {s.short_index: s for s in plan.shorts}
        return self._cache[project_name]

    def __call__(self, project_name: str, short_index: int) -> ShortPublishRecord:
        shorts = self._project(project_name)
        try:
            return shorts[short_index]
        except KeyError:
            raise LookupError(
                f"publish plan for project {project_name!r} has no short_index "
                f"{short_index}; the sidecar and the queue disagree"
            ) from None


class PrivacyAttestationLoader:
    """``delivery row -> the privacy attestation covering its media``.

    Linkage: the day-master encoder writes one attestation per DAY beside its
    blur mask in the stage cache; Phase D places the copies beside the run's
    ``*_publish_plan.json`` sidecars — so ``deliveries.sidecar_path``, already
    recorded per row and already the bridge ``SidecarRecordLoader`` uses,
    locates the attestations too. Nothing new has to be threaded through
    enqueue, and a row from a different run reads its OWN run's attestations.
    Rows predating ``sidecar_path`` fall back to ``--sidecar-dir``, exactly as
    the record loader does.

    A run's days are merged worst-state-wins: a delivery names a project, not
    a day, so one unverified day holds the run.
    """

    def __init__(self, sidecar_dir: Path):
        self._dir = Path(sidecar_dir)
        self._cache: Dict[str, Optional[Dict]] = {}

    def __call__(self, row) -> Optional[Dict]:
        sidecar_path = row["sidecar_path"]
        base = Path(sidecar_path).parent if sidecar_path else self._dir
        key = str(base)
        if key not in self._cache:
            docs = []
            for path in sorted(base.glob(PRIVACY_ATTESTATION_GLOB)):
                # A malformed attestation is not a pass: let it raise, and the
                # drain's fail-closed handler turns it into a hold.
                docs.append(json.loads(path.read_text(encoding="utf-8")))
            sidecars = (
                [Path(sidecar_path)] if sidecar_path else sorted(base.glob("*_publish_plan.json"))
            )
            self._cache[key] = bind_owner_reviews(
                merge_privacy_attestations(docs), plan_media_sha256s(sidecars)
            )
        return self._cache[key]


def _verified_path(record: ShortPublishRecord) -> Path:
    """The record's media path, but only once the file on disk still matches
    the fingerprint taken when the plan was written.

    A delivery fires days to weeks after its plan, by which time the drive can
    be unmounted, the run directory moved, or the short deleted outright. The
    fingerprint is on the record, so a missing/swapped/truncated file is
    detectable — this is where that check is spent, immediately before an
    upload rather than after one.

    Failures raise :class:`TransientMediaError`, so the drain retries WITHOUT
    counting against ``max_attempts``: an unmounted drive is operator-fixable
    and burning the delivery would need a manual re-enqueue.
    """
    try:
        verify_media(record)
    except MediaVerificationError as exc:
        raise TransientMediaError(str(exc)) from exc
    return Path(record.media.path)


def _read_media(record: ShortPublishRecord) -> bytes:
    """Meta adapters upload from memory. The path is on the record already
    (``MediaFingerprint.path``) — no separate media lookup is needed."""
    return _verified_path(record).read_bytes()


def _photo_image_url_loader(site_root: Path):
    """Build ``PhotoCarouselAdapter``'s ``media_image_url_loader``: resolves a bare ``MediaFingerprint`` (a photo/carousel
    record's own ``media`` or one of its ``additional_media`` items) to the
    publicly-reachable ``image_url`` it publishes under — the Meta photo
    container API wants a URL, not raw bytes (see
    ``photo_graph_client.py``'s module docstring). ``site_root`` is bound
    once per call so a second brand's config actually reaches the URL
    deriver instead of falling back to a default site checkout.

    Reuses ``verify_media``'s fingerprint-vs-disk check first, exactly as
    ``_read_media``/the old ``_read_photo_media`` did — an unmounted drive
    still retries via ``TransientMediaError`` without burning
    ``max_attempts``, before any URL is derived.

    A path that isn't under the site's served
    ``static/images/journeys/<slug>/<filename>`` layout (e.g. a resized
    social copy) is a distinct, permanent failure — never a guess — raised
    as ``PhotoPermanentError`` so the handler translates it straight to
    ``PermanentDeliveryError`` instead of leaving it to retry forever."""

    def loader(fingerprint) -> str:
        try:
            verify_media(SimpleNamespace(media=fingerprint))
        except MediaVerificationError as exc:
            raise TransientMediaError(str(exc)) from exc
        try:
            return image_url_for_media_path(fingerprint.path, site_root=site_root)
        except PhotoImageUrlError as exc:
            raise PhotoPermanentError(str(exc)) from exc

    return loader


def _tiktok_rendition_path(record: ShortPublishRecord) -> Path:
    """The file TikTok gets: an H.264 rendition, never the HEVC master -- see
    ``publishing/tiktok_rendition.py`` for the live evidence. The master is
    fingerprint-verified FIRST (the rendition is derived from it and has no
    fingerprint of its own), then transcoded if it is not already H.264. The
    TikTok Studio pack copies this path; the legacy upload modes read it.
    """
    source = _verified_path(record)
    return ensure_h264_rendition(source, codec=record.media.codec)


def _read_tiktok_media(record: ShortPublishRecord) -> bytes:
    return _tiktok_rendition_path(record).read_bytes()


def _read_instagram_media(record: ShortPublishRecord) -> bytes:
    return _instagram_media_path(record).read_bytes()


def _instagram_media_path(record: ShortPublishRecord) -> Path:
    """Instagram caps Reels at 25 Mbps and stalls on over-cap masters — see
    ``publishing/tiktok_rendition.py``. Master verified FIRST, then a
    rendition is built only if the master is over the cap."""
    source = _verified_path(record)
    # The fingerprint's size and duration were just checked against the file,
    # so their ratio IS the container's average bitrate -- no ffprobe needed.
    media = record.media
    bitrate = (
        int(media.size_bytes * 8 / media.duration_seconds) if media.duration_seconds > 0 else None
    )
    return ensure_instagram_rendition(source, bitrate_bps=bitrate)


def _music_reader(config, platform: str, path_for):
    """The Meta reader for ``platform``: the licensed-music copy for a Short in
    the music half of ``policy.shorts_music``, the muted file otherwise
    (``publishing/shorts_music.py``). With no test declared it is the plain
    reader. Reading the policy can never stop a drain: a bad block posts every
    Short muted and says why."""
    from ...console.settings import current_brand
    from ...publishing import shorts_music
    from ...publishing.brand_policy import load_brand_policy

    plain = _read_instagram_media if platform == "instagram" else _read_media
    try:
        slug = current_brand()
        test = load_brand_policy(slug).shorts_music
    except (ValueError, OSError) as exc:
        logger.warning("shorts music: policy unreadable, every Short posts muted: %s", exc)
        return plain
    storage = getattr(getattr(config, "seo", None), "storage_path", None)
    if test is None or not storage:
        return plain
    return shorts_music.with_music(
        platform,
        path_for,
        test=test,
        folder=shorts_music.music_dir(slug) if slug else None,
        storage_dir=Path(storage),
    )


def _media_path(record: ShortPublishRecord) -> Path:
    return _verified_path(record)


def _routed(config, platform: str) -> bool:
    return getattr(config.drive, f"publishing_route_{platform}", "off") == "first_party"


def guard_platform_limits(handlers, loader):
    """Wrap each facebook/instagram/youtube handler with the last look before its upload:
    a reel over that platform's limit (``platform_limits``) is refused, never tried. The
    row fails permanently with the violation as its reason; the pass's own hold normally
    parks it first, so this is for a row that slipped between the two."""

    def guarded(platform, inner):
        def handler(row):
            found = platform_limits.record_violations(
                platform, loader(row["project_name"], row["short_index"])
            )
            if found:
                raise PermanentDeliveryError(
                    f"over {platform}'s limit, not uploaded: " + "; ".join(found)
                )
            inner(row)

        return handler

    return {
        name: guarded(name, inner) if name in platform_limits.DELIVERY_KIND else inner
        for name, inner in handlers.items()
    }


def _validate_held_scopes(conn, config, ignore: bool, reason: str) -> set:
    """U-R2: the (platform, project) pairs this drain must hold because
    ``publishing-status --validate`` names a problem on them. Computed after
    the reconcilers so a row they just settled no longer holds its pair.
    ``--ignore-validate --reason`` holds nothing and audits the override."""
    credentials_dir = getattr(getattr(config, "seo", None), "credentials_dir", None)
    problems = gating_problems(
        conn,
        credentials_dir,
        storage_path=getattr(getattr(config, "seo", None), "storage_path", None),
    )
    if not problems:
        return set()
    if ignore:
        record_ignore_validate(conn, problems, reason=reason, command="dispatch-queue")
        print(f"warning: --ignore-validate: {len(problems)} validate problem(s) overridden")
        return set()
    print("validate gate: holding these platform/project pairs (other pairs drain normally):")
    for problem in problems:
        print(problem.line())
    print(f"See: {VALIDATE_COMMAND}. Override only with --ignore-validate --reason '<why>'.")
    return {(p.platform, p.project) for p in problems}


def _run_queue_repair(conn, config, *, apply: bool) -> None:
    """Repair queued YouTube Shorts the final-text review would refuse, BEFORE the drain
    reads them (a refusal at dispatch burns an attempt and the slot is never refilled).
    One ``QUEUE_REPAIR`` line per row. Never fatal: a repair failure must not stop the
    drain of rows that are fine."""
    from ...publishing.queue_repair import config_stages_dir_for, repair_queued_shorts

    stages_dir_for = config_stages_dir_for(config)

    def geocoder():
        from ...pipeline.gps_enrichment import _build_shared_geocoder

        return _build_shared_geocoder()

    try:
        results = repair_queued_shorts(
            conn, apply=apply, stages_dir_for=stages_dir_for, geocoder_factory=geocoder
        )
        for r in results:
            print(r.line())
    except Exception as exc:  # noqa: BLE001
        print(f"QUEUE_REPAIR skipped ({exc.__class__.__name__}: {exc})")
        return
    _run_slot_refill(conn, config, results, apply=apply)


def _run_instagram_hashtag_repair(conn, *, apply: bool) -> None:
    """Cut the Instagram hashtags of every queued or planned post written before
    Instagram's 5-tag cap (``publishing/instagram_hashtag_repair.py``), BEFORE anything
    loads a sidecar: the Instagram publish gates refuse an over-cap caption or comment,
    so an approved post would never go out. One ``IG_HASHTAG_REPAIR`` line per change; one summary alert
    for the pass. Never fatal: the publish gates still refuse whatever stays over the cap.
    Without ``apply`` the changes are printed and nothing is written."""
    from ...publishing.instagram_hashtag_repair import repair_queue

    try:
        report = repair_queue(conn, apply=apply)
    except Exception as exc:  # noqa: BLE001
        print(f"IG_HASHTAG_REPAIR skipped ({exc.__class__.__name__}: {exc})")
        return
    for line in report.lines():
        print(line if apply else f"(dry run) {line}")


def _run_lead_repair(conn, *, apply: bool) -> None:
    """Re-title every queued reel whose lead names only a place with the generator's drive
    lead (``publishing/lead_repair.py``), BEFORE the drain: the reel-title hold would keep
    it from posting, and the nightly re-write can't reach recovery rows or asset reels. One
    ``LEAD_REPAIR`` line per change or item left held; one summary alert for the pass.
    Never fatal: the drain still holds whatever stays place-only. Without ``apply`` the
    changes are printed and nothing is written."""
    from ...publishing import lead_repair

    try:
        report = lead_repair.repair_queue(conn, apply=apply)
    except Exception as exc:  # noqa: BLE001
        print(f"LEAD_REPAIR skipped ({exc.__class__.__name__}: {exc})")
        return
    for line in report.lines():
        print(line if apply else f"(dry run) {line}")


def _run_refusal_rerun(conn) -> None:
    """Run every Short refused at enqueue or held as near-identical that this release has
    not judged once more (``publishing/refusal_rerun.py``). One ``REFUSAL_RERUN`` line per
    item it ran. Never fatal: a failure here must not stop the drain."""
    from ...publishing import queue_time
    from ...publishing.refusal_rerun import rerun_refusals

    try:
        for rerun in rerun_refusals(conn, day_public=queue_time.site_day_public):
            print(rerun.line())
    except Exception as exc:  # noqa: BLE001
        print(f"REFUSAL_RERUN skipped ({exc.__class__.__name__}: {exc})")


def _run_drive_cadence(conn, *, apply: bool) -> None:
    """The owner's drive cap (``publishing/drive_cadence.py``): each queued long-form drive
    Short over the cap rolls forward to the first day it fits; on a platform that takes no
    drive Shorts it is cancelled. One ``DRIVE_CADENCE`` line per move. Never fatal; the
    dispatch gate (``drive_cadence.gate``) holds any row a failed move left behind.
    Without ``apply`` the moves are printed and nothing is written."""
    from ...publishing import drive_cadence

    try:
        now = datetime.now(timezone.utc).isoformat()
        for move in drive_cadence.apply(conn, now, write=apply):
            print(move.line() if apply else f"(dry run) {move.line()}")
    except Exception as exc:  # noqa: BLE001
        print(f"DRIVE_CADENCE skipped ({exc.__class__.__name__}: {exc})")


def _run_slot_refill(conn, config, repairs, *, apply: bool) -> None:
    """After the repair: a queued Short still refused inside the lead hands its slot to the
    next ready Short, and a failed review refusal that now passes is requeued
    (``publishing/queue_slot_refill.py``). One ``QUEUE_SLOT`` / ``QUEUE_RECOVER`` /
    ``QUEUE_FAILED`` line per action. Never fatal; without ``apply`` nothing is written."""
    from ...publishing.queue_slot_refill import config_grid, refill_slots

    refusals = {
        r.delivery_id: (r.reason or "refused") if r.outcome == "still_refused" else None
        for r in repairs
    }
    try:
        for action in refill_slots(
            conn,
            apply=apply,
            now=datetime.now(timezone.utc),
            refusals=refusals,
            grid_for=config_grid(config),
        ):
            print(action.line())
    except Exception as exc:  # noqa: BLE001
        print(f"QUEUE_SLOT skipped ({exc.__class__.__name__}: {exc})")


def _run_instagram_replace(conn, config, sidecar_dir: Path) -> None:
    """One automatic replacement row for each Instagram row that just went
    ``failed_permanent``, behind ``queue recover-terminal``'s own Instagram gates
    (``publishing/queue_slot_refill.replace_failed_instagram``). One ``IG_REPLACE`` /
    ``IG_REPLACE_REFUSED`` line per row. Never fatal: a Graph blip must not stop the drain."""
    from ...publishing.queue_slot_refill import config_grid, replace_failed_instagram
    from .queue_recover import _build_real_deps, _instagram_gates

    try:
        # The deps are built lazily (credentials, Graph client) only when a row needs them.
        failed = conn.execute(
            "SELECT 1 FROM deliveries WHERE platform='instagram' AND shadow=0 "
            "AND status='failed_permanent' LIMIT 1"
        ).fetchone()
        if failed is None:
            return
        deps = _build_real_deps(conn, config, sidecar_dir, "instagram")
        for action in replace_failed_instagram(
            conn,
            apply=True,
            now=datetime.now(timezone.utc),
            grid_for=config_grid(config),
            gates=lambda row, now: _instagram_gates(row, deps, now),
        ):
            print(action.line())
    except Exception as exc:  # noqa: BLE001
        print(f"IG_REPLACE skipped ({exc.__class__.__name__}: {exc})")


def _hold_roots(config) -> List[Path]:
    """The config's ``intermediate_folder``, where a drive run off a drvfs output stages (and so
    where its ``no-auto-resume`` hold sits), for the drain's operator hold."""
    folder = getattr(getattr(config, "paths", None), "intermediate_folder", "") or ""
    return [Path(folder)] if folder else []


def cmd_dispatch_queue(args, config) -> int:
    """``dispatch-queue``; an ``--apply`` pass leaves its heartbeat
    (``dispatch_heartbeat``), so a drain that stopped is seen before its next slot."""
    started = datetime.now(timezone.utc)
    rc = -1
    try:
        rc = _dispatch_queue(args, config)
        return rc
    finally:
        if getattr(args, "apply", False) and Path(config.seo.storage_path).is_absolute():
            try:
                write_heartbeat(
                    config.seo.storage_path, started_at=started,
                    finished_at=datetime.now(timezone.utc), rc=rc,
                )  # fmt: skip
            except OSError as exc:
                logger.error("dispatch-queue: heartbeat not written: %s", exc)


def _dispatch_queue(args, config) -> int:
    # A relative storage_path resolves against the CALLER's cwd, and
    # open_queue_db creates what it does not find -- so a drain started from
    # the wrong directory silently opened an EMPTY queue, reported
    # "non-terminal deliveries: none" and exited 0. Refuse before touching
    # any database: publishing nothing must never look like nothing to do.
    if not Path(config.seo.storage_path).is_absolute():
        print(
            f"Error: seo.storage_path is relative ({config.seo.storage_path!r}), so the queue "
            "would resolve against this process's working directory and could be a different, "
            "empty database than the one enqueue-plan wrote to. Set an absolute path in "
            "config.yaml, or run from the service directory where its config.yaml is found."
        )
        return 1

    ignore_validate = getattr(args, "ignore_validate", False)
    ignore_reason = (getattr(args, "reason", None) or "").strip()
    if ignore_validate and not ignore_reason:
        print("Error: --ignore-validate needs --reason '<why>' (written to the audit log).")
        return 1

    sidecar_dir = Path(args.sidecar_dir) if args.sidecar_dir else Path(config.seo.storage_path)
    conn = open_queue_db(config.seo.storage_path)
    try:
        pending = conn.execute(
            "SELECT platform, COUNT(*) AS n FROM deliveries "  # noqa: S608
            f"WHERE status NOT IN ({_TERMINAL_PLACEHOLDERS}) AND shadow = 0 "
            "GROUP BY platform",
            TERMINAL_STATUSES,
        ).fetchall()
        shadow_count = conn.execute(
            "SELECT COUNT(*) AS n FROM deliveries "  # noqa: S608
            f"WHERE status NOT IN ({_TERMINAL_PLACEHOLDERS}) AND shadow = 1",
            TERMINAL_STATUSES,
        ).fetchone()["n"]
        routed = [p for p in ("youtube", "instagram", "facebook", "tiktok") if _routed(config, p)]
        now = datetime.now(timezone.utc).isoformat()
        not_due = conn.execute(
            "SELECT COUNT(*) AS n, MIN(scheduled_at) AS next FROM deliveries "  # noqa: S608
            f"WHERE status NOT IN ({_TERMINAL_PLACEHOLDERS}) AND shadow = 0 "
            "AND scheduled_at IS NOT NULL AND scheduled_at > ?",
            (*TERMINAL_STATUSES, now),
        ).fetchone()

        print(f"queue: {config.seo.storage_path}/social_queue.sqlite3")
        summary = ", ".join(f"{r['platform']}={r['n']}" for r in pending) or "none"
        print(f"non-terminal deliveries: {summary}")
        if not_due["n"]:
            # Otherwise a correctly-holding queue reads as a stuck one: the
            # rows are non-terminal but their publish slot has not arrived.
            print(f"not yet due (waiting for their slot): {not_due['n']}, next {not_due['next']}")
        print(f"platforms routed first_party: {routed or 'none'}")
        if shadow_count:
            # Say so explicitly: a shadow row sits non-terminal forever, and
            # without this line it reads as a stuck delivery.
            print(f"shadow (never published): {shadow_count}")

        if not args.apply:
            _run_instagram_hashtag_repair(conn, apply=False)
            _run_lead_repair(conn, apply=False)
            _run_drive_cadence(conn, apply=False)
            if "youtube" in routed:
                _run_queue_repair(conn, config, apply=False)
            print("\nDRY RUN - no platform API was called and nothing was published.")
            print("Re-run with --apply to drain.")
            return 0

        if not routed:
            # Not an error: every route still on metricool means the CSV
            # path is live and there is legitimately nothing to drain.
            print("\nNo platform is routed first_party; nothing to drain.")
            logger.info("CONFIRMED_LIVE skipped: no platform is routed first_party")
            return 0

        # Before anything below loads a sidecar (backfill, refusal rerun, drive cadence,
        # the repairs, the loader): a plan queued before Instagram's 5-hashtag cap is cut
        # to it, so its approved posts go out instead of being refused by the IG gates.
        _run_instagram_hashtag_repair(conn, apply=True)
        # A reel queued before the reel-title rule leads with a place only: re-titled with
        # the drive lead here, so the drain posts it instead of holding it past its slot.
        _run_lead_repair(conn, apply=True)

        # BEFORE the drain: a draft a human published in the app parks at
        # awaiting_manual_publish with next_attempt_at=9999, so the drain
        # cannot see it and the row advertises an outstanding chore that is
        # actually a live post. Never fatal -- a TikTok blip here must not
        # stop today's shorts.
        try:
            reconciler = build_tiktok_reconciler(config, routed)
        except Exception as exc:  # noqa: BLE001
            reconciler = None
            if is_auth_blocked(exc):
                _pause_tiktok_for_auth(conn, exc)
            print(f"reconcile: skipped ({exc.__class__.__name__})")
        if reconciler is not None:
            poll, permalink_for = reconciler
            rec = reconcile_awaiting_manual(conn, poll=poll, permalink_for=permalink_for)
            if rec.polled:
                print(
                    f"reconciled: polled={rec.polled} published={rec.published} failed={rec.failed}"
                )
            for err in rec.errors:
                print(f"  error: {err}")

        # Rows enqueued before first comments existed carry no text; fill it
        # from their sidecars once per run, before the comment drains below.
        if any(_routed(config, p) for p in ("youtube", "instagram", "facebook")):
            bf = backfill_first_comment_text(conn)
            if bf.filled or bf.skipped:
                print(f"first_comment_backfill: filled={bf.filled} skipped={bf.skipped}")

        # Before the repair and the loader below: a refused or held Short the running
        # release has not judged yet runs once more through its normal path, so one this
        # release queues (or heals) is drained, repaired and slotted like any other.
        _run_refusal_rerun(conn)

        # Before the repair and the loader: every queued long-form drive Short moves to a
        # slot inside the owner's drive cap (publishing/drive_cadence.py), plan and row
        # together, so the loader reads the moved plan and nothing over the cap goes late.
        _run_drive_cadence(conn, apply=True)

        # Before the loader below caches any sidecar: a repaired sidecar must be the one
        # the drain reads.
        if "youtube" in routed:
            _run_queue_repair(conn, config, apply=True)
        # A reel that just went failed_permanent gets one automatic replacement row, so the
        # loader and drain below see it this same pass when its slot is already due.
        if "instagram" in routed:
            _run_instagram_replace(conn, config, sidecar_dir)

        loader = SidecarRecordLoader(sidecar_dir, conn=conn)
        # U-R5(b): Instagram rows parked on "Media ID is not available" are
        # decided by an account scan BEFORE the drain reads the queue, so a
        # proven-absent row re-queued here is drained this same pass. Never a
        # blind retry; never fatal -- a Graph blip must not stop the shorts.
        if "instagram" in routed:
            try:
                recent_media = build_ig_media_scanner(config)
            except Exception as exc:  # noqa: BLE001
                recent_media = None
                print(f"ig reconcile: skipped ({exc.__class__.__name__})")
            if recent_media is not None:
                ig = reconcile_awaiting_ig(
                    conn,
                    recent_media=recent_media,
                    record_loader=loader,
                    now=datetime.now(timezone.utc).isoformat(),
                )
                if ig.considered or ig.errors:
                    print(
                        f"ig reconcile: considered={ig.considered} published={ig.published} "
                        f"retried={ig.retried} failed={ig.failed} unprovable={ig.unprovable}"
                    )
                for err in ig.errors:
                    print(f"  error: {err}")
        # ONE identity for the pass. drain_queue takes the lease and the
        # adapters re-take it before their irreversible call; with two
        # different ids that second acquire can never succeed and every
        # delivery dies as "leased by another worker".
        worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        # ONE attestation loader for the pass: the pack sweep and the drain
        # hold a short back for the same reason, from the same files.
        privacy = PrivacyAttestationLoader(sidecar_dir)
        # In pack mode TikTok's rows are written to the Studio pack
        # folder for the owner to schedule, BEFORE the drain reads the queue.
        # Never fatal -- a missing drive must not stop today's other shorts.
        # The counts ride on the summary line (the only line the cron keeps).
        pack_counts = {"packed": 0, "errors": 0, "already": 0, "held": 0}
        pack_reconcile_errors = 0
        pack_reconcile_ambiguous = 0
        tiktok_mode = None
        tiktok_mode_invalid = False
        pack_mode = False
        if "tiktok" in routed:
            try:
                tiktok_mode = resolve_tiktok_mode()
                pack_mode = tiktok_mode == "pack"
            except ValueError as exc:
                # A bad mode takes TikTok out of this pass, nothing else: the
                # other platforms still drain and the summary says so.
                tiktok_mode_invalid = True
                print(f"tiktok: skipped for this pass ({exc})")
                routed = [p for p in routed if p != "tiktok"]
        if pack_mode:
            # Close the rows the owner already posted from Studio, from
            # TikTok's read-only video list. Best effort: any failure here
            # (credentials, HTTP) costs the reconcile and nothing else.
            try:
                list_page, pack_permalink_for = build_pack_reconciler(config)
                packed_rec = reconcile_packed(
                    conn,
                    list_videos=list_page,
                    permalink_for=pack_permalink_for,
                    record_loader=loader,
                    now=datetime.now(timezone.utc),
                )
            except Exception as exc:  # noqa: BLE001
                pack_reconcile_errors = 1
                print(f"  error: tiktok reconcile: skipped ({exc.__class__.__name__}: {exc})")
            else:
                pack_reconcile_errors = len(packed_rec.errors)
                pack_reconcile_ambiguous = packed_rec.ambiguous
                if packed_rec.considered or packed_rec.errors:
                    print(
                        f"tiktok reconcile: considered={packed_rec.considered} "
                        f"published={packed_rec.published} ambiguous={packed_rec.ambiguous} "
                        f"errors={len(packed_rec.errors)}"
                    )
                for line in (*packed_rec.ambiguous_rows, *packed_rec.errors):
                    print(f"  error: {line}")
            try:
                swept = sweep_queued(
                    conn,
                    loader,
                    _tiktok_rendition_path,
                    worker_id=worker_id,
                    pack_dir=resolve_pack_dir(),
                    privacy_attestations=privacy,
                )
            except Exception as exc:  # noqa: BLE001
                pack_counts["errors"] = 1
                print(f"tiktok pack: failed ({exc.__class__.__name__}: {exc})")
            else:
                pack_counts.update(
                    packed=swept.packed,
                    errors=len(swept.errors),
                    already=swept.already_packed,
                    held=swept.held_privacy,
                )
                if swept.paused:
                    print("tiktok pack: skipped (tiktok is paused)")
                elif swept.considered or swept.errors:
                    print(
                        f"tiktok pack: packed={swept.packed} "
                        f"already_packed={swept.already_packed} held={swept.held_privacy} "
                        f"leased_elsewhere={swept.skipped_leased} errors={len(swept.errors)}"
                        f" dir={resolve_pack_dir()}"
                    )
                for err in (*swept.holds, *swept.errors):
                    print(f"  error: {err}")

        handlers = guard_platform_limits(
            _build_routed_handlers(conn, loader, config, routed, worker_id=worker_id), loader
        )
        held_scopes = _validate_held_scopes(conn, config, ignore_validate, ignore_reason)
        # Missed slots, every kind: an approved item late for a reason a retry fixes goes
        # through this very drain; the rest are alerted after it (queue_time).
        pass_now = datetime.now(timezone.utc).isoformat()
        try:
            book_day_reel_slots(conn, config, pass_now)
        except Exception:  # noqa: BLE001 -- an observer must never fail the drain
            logger.exception("dispatch-queue: day-reel slot booking failed; continuing")
        try:
            # A row still queued over its platform's limit is held now (one push, below).
            platform_limits.hold_over_limit_rows(conn, loader, pass_now)
        except Exception:  # noqa: BLE001 -- an observer must never fail the drain
            logger.exception("dispatch-queue: platform-limit hold failed; continuing")
        try:
            late = queue_time.before_drain(conn, pass_now)
        except Exception:  # noqa: BLE001 -- an observer must never fail the drain
            logger.exception("dispatch-queue: missed-slot retry pass failed; continuing")
            late = []
        result = drain_queue(
            conn,
            handlers,
            # The pass's own clock: before_drain just recorded this pass at pass_now, and a
            # later "now" here would read that record as an earlier pass since the slot
            # (queue_time.is_late), moving every day reel its first pass is taking.
            now=pass_now,
            owner=worker_id,
            privacy_attestations=privacy,
            held_scopes=held_scopes,
            place_label_problem=row_place_label_check(loader),
            hold_roots=_hold_roots(config),
            reel_live_lookup=build_reel_live_lookup(config),
            reel_day_public=_reel_day_public,
            reel_slot_for=_reel_slot_for(config),
        )
        # Each missed slot is alerted once per item per slot and pushed at once, every
        # kind, with its cause; never folded into an earlier push of the same hold. First,
        # so a day reel's hold that its missed-slot alert said is not pushed again below.
        try:
            record_and_push_missed_slots(conn, late, result.errors)
        except Exception:  # noqa: BLE001 -- an observer must never fail the drain
            logger.exception("dispatch-queue: missed-slot alerts failed; continuing")
        # Every other day-reel hold reaches the owner's phone once per reason.
        try:
            push_day_reel_holds(conn)
            push_day_reel_nudges(conn)
        except Exception:  # noqa: BLE001 -- an observer must never fail the drain
            logger.exception("dispatch-queue: day-reel hold push failed; continuing")
        # A week before a publishing token expires (read once a day, one push per expiry date).
        try:
            push_token_expiry_alerts(config)
        except Exception:  # noqa: BLE001 -- an observer must never fail the drain
            logger.exception("dispatch-queue: token expiry warning failed; continuing")

        # (who, result) for each first-comment drain that ran: added up onto
        # the summary line, the only line the cron log keeps (see below).
        comment_results = []

        # A YouTube first comment, scheduled 24h after publish. Only
        # when YouTube is actually routed first_party -- ``service_factory``
        # is lazy (built at most once, only if a row is due), so a run with
        # no other platform routed to YouTube never pays the SOPS-decrypt
        # cost for a client it would never use.
        if "youtube" in routed:
            fc_result = drain_first_comments(
                conn, service_factory=lambda: _build_youtube_comments_service(config)
            )
            if fc_result.errors or any(
                (fc_result.posted, fc_result.failed, fc_result.needs_reauth)
                + (fc_result.stale, fc_result.corrected, fc_result.correction_capped)
                + (fc_result.held,)
            ):
                print(
                    f"first_comment: posted={fc_result.posted} failed={fc_result.failed}"
                    + (" needs_reauth=1" if fc_result.needs_reauth else "")
                    + (f" held_operator={fc_result.held}" if fc_result.held else "")
                    + (f" stale={fc_result.stale}" if fc_result.stale else "")
                    + (f" corrected={fc_result.corrected}" if fc_result.corrected else "")
                    + (f" correction_capped={n}" if (n := fc_result.correction_capped) else "")
                )
                for err in fc_result.errors:
                    print(f"  error: {err}")
            comment_results.append(("youtube", fc_result))

        # Dispatch has run. Confirm which scheduled Shorts went public (records
        # ``platform_live``); a failure here warns and never changes the exit code,
        # and the next tick asks again.
        _confirm_live(conn, config, routed)

        # Instagram / Facebook first comments: same lazy-factory rule, each
        # platform only when routed first_party.
        meta_factories = _meta_comment_factories(config, routed)
        if meta_factories:
            mc_result = drain_meta_first_comments(conn, adapter_factories=meta_factories)
            if mc_result.errors or any(
                (mc_result.posted, mc_result.failed, mc_result.needs_reauth)
                + (mc_result.stale, mc_result.corrected, mc_result.correction_capped)
                + (mc_result.held,)
            ):
                print(
                    f"first_comment: posted={mc_result.posted} failed={mc_result.failed}"
                    + (" needs_reauth=1" if mc_result.needs_reauth else "")
                    + (f" held_operator={mc_result.held}" if mc_result.held else "")
                    + (f" stale={mc_result.stale}" if mc_result.stale else "")
                    + (f" corrected={mc_result.corrected}" if mc_result.corrected else "")
                    + (f" correction_capped={n}" if (n := mc_result.correction_capped) else "")
                )
                for err in mc_result.errors:
                    print(f"  error: {err}")
            comment_results.append(("meta", mc_result))

        # Each published day reel's and photo post's Facebook and Instagram story,
        # once its feed post there is live (meta_surfaces: never twice on any surface).
        _post_reel_stories(conn, config, routed)

        # The proof receipt of every item that has finished posting, on every route
        # (publishing/post_receipt_store.py): read back from each platform's API,
        # written beside the queue, and each red one alerted at once. Never fails the pass.
        receipts = _run_post_receipts(conn, config)

        # This is the ONLY drain path that actually runs in production
        # (a scheduled drain invokes this command hourly) -- `check_missed_slots`
        # previously fired only from the console's in-process Ticker, which
        # nothing starts here, so a missed slot was never notified. An
        # observer must never fail the drain it rides along with: a broken
        # webhook or a queue read error here must not turn a healthy publish
        # pass into a failed one.
        try:
            notify.check_missed_slots(config=config)
        except Exception:  # noqa: BLE001 -- an observer must never fail the drain
            logger.exception("dispatch-queue: missed-slot observer failed; continuing")

        # Phone push for a row this very pass parked (a TikTok inbox draft) or failed:
        # AFTER the drain so it is announced in the pass that made it. Same rule as
        # above -- an observer, never a reason to fail the run or move its summary line.
        try:
            notify.check_queue_regressions(config=config)
        except Exception:  # noqa: BLE001 -- an observer must never fail the drain
            logger.exception("dispatch-queue: queue-regression observer failed; continuing")

        # ON the summary line, not after it: the scheduled drain logs `tail -1`
        # of this output, so a separate line would displace the summary from
        # the log and a line printed earlier would never reach it. A delivery
        # in `awaiting_manual_publish` is one no drain can ever advance --
        # TikTok's inbox route parks it until a human taps Post in the app --
        # so a pass that reports only what it attempted is silent about every
        # short sitting unpublished.
        awaiting = conn.execute(
            "SELECT COUNT(*) FROM deliveries WHERE status='awaiting_manual_publish'"
        ).fetchone()[0]
        # Per-delivery errors print ABOVE the summary: the scheduled drain logs
        # `tail -1`, so anything after the summary line displaces it.
        for err in result.errors:
            print(f"  error: {err}")
        for line in receipts.lines:
            print(f"  {line.splitlines()[0]}")
        for err in receipts.errors:
            print(f"  error: {err}")
        fc_posted = sum(r.posted for _, r in comment_results)
        fc_failed = sum(r.failed for _, r in comment_results)
        fc_reauth = ",".join(who for who, r in comment_results if r.needs_reauth)
        fc_stale = sum(r.stale for _, r in comment_results)
        fc_corrected = sum(r.corrected for _, r in comment_results)
        fc_capped = sum(r.correction_capped for _, r in comment_results)
        print(
            f"\nattempted={result.attempted} succeeded={result.succeeded} "
            f"retried={result.retried} failed_permanent={result.failed_permanent} "
            f"skipped_leased={result.skipped_leased} "
            f"skipped_no_handler={result.skipped_no_handler} "
            f"awaiting_manual_publish={awaiting}"
            # first_party names the adapter route, not proof of an API
            # publish. Keep the actual mode and reconciliation uncertainty
            # on the line cron retains; parked rows alone prove no outcome.
            + (f" tiktok_mode={tiktok_mode}" if tiktok_mode else "")
            + (f" tiktok_reconcile_errors={pack_reconcile_errors}" if pack_reconcile_errors else "")
            + (
                f" tiktok_reconcile_ambiguous={pack_reconcile_ambiguous}"
                if pack_reconcile_ambiguous
                else ""
            )
            # Only when non-zero: the cron log is read by eye and a
            # permanent `throttled=0` trains everyone to skip the field.
            + (f" throttled={result.throttled}" if result.throttled else "")
            # Parked this pass by dispatch.UNCOUNTED_RETRY_BOUND; each has an incident.
            + (f" needs_operator={result.needs_operator}" if result.needs_operator else "")
            # Same rule, and this one matters more: a non-zero value means a
            # worker died mid-attempt since the last pass. Printing
            # `reconciled_interrupted=0` on every healthy run is how that
            # stops being read at all.
            + (
                f" reconciled_interrupted={result.reconciled_interrupted}"
                if result.reconciled_interrupted
                else ""
            )
            # The first-comment lines above never reach the cron log: a pass
            # that posted comments read the same there as a pass with none
            # due. Both drains added up; only when non-zero, like the rest.
            + (f" first_comment_posted={fc_posted}" if fc_posted else "")
            + (f" first_comment_failed={fc_failed}" if fc_failed else "")
            + (f" first_comment_needs_reauth={fc_reauth}" if fc_reauth else "")
            + (f" first_comment_stale={fc_stale}" if fc_stale else "")
            + (f" first_comment_corrected={fc_corrected}" if fc_corrected else "")
            + (f" first_comment_correction_capped={fc_capped}" if fc_capped else "")
            # The proof receipts: a red one is the line the owner must hear about.
            + (f" receipts_written={receipts.written}" if receipts.written else "")
            + (f" receipts_red={receipts.red}" if receipts.red else "")
            + (f" receipt_errors={len(receipts.errors)}" if receipts.errors else "")
            # TikTok pack sweep: its own lines never reach the cron log, so a
            # drive that is offline would read like a healthy idle hour.
            + (f" tiktok_packed={pack_counts['packed']}" if pack_counts["packed"] else "")
            + (f" tiktok_pack_errors={pack_counts['errors']}" if pack_counts["errors"] else "")
            + (f" tiktok_already_packed={pack_counts['already']}" if pack_counts["already"] else "")
            + (f" tiktok_pack_held={pack_counts['held']}" if pack_counts["held"] else "")
            + (" tiktok_mode_invalid=1" if tiktok_mode_invalid else "")
            # Same line, not a separate one -- see the comment above. A pass
            # that skipped due work for a missing handler must not read like
            # healthy inactivity just because attempted/succeeded/
            # failed_permanent are all zero.
            + (" Blocked: publishing route unavailable" if result.blocked_no_route else "")
            # Same line, same rule, and the loudest of the three: a held pass
            # means media whose required privacy classes were never verified
            # was refused at the irreversible step. Printed only when
            # non-zero so it never becomes a field nobody reads.
            + (f" held_validate={result.held_validate}" if result.held_validate else "")
            + (
                f" held_operator={result.held_operator} Held: operator hold"
                if result.held_operator
                else ""
            )
            + (
                f" held_place_label={result.held_place_label} Held: place label not verified for the clip"
                if result.held_place_label
                else ""
            )
            + (
                f" held_privacy_unverified={result.held_privacy_unverified}"
                " Held: privacy classes unverified"
                if result.held_for_privacy_review
                else ""
            )
        )
        # A drain pass that recorded per-delivery errors is still a
        # successful pass: drain_queue never lets one bad delivery abort the
        # rest, and the bad ones are retried or already terminal.
        return 0
    except PublishPlanFormatError as exc:
        logger.error("dispatch-queue: %s", exc)
        return 1
    finally:
        conn.close()


class _LazyYouTubeService:
    """Builds the YouTube client on first use, so a tick with no scheduled row
    to confirm never pays the credential-decrypt cost."""

    def __init__(self, config):
        self._config = config
        self._service = None

    def videos(self):
        if self._service is None:
            self._service = _build_youtube_comments_service(self._config)
        return self._service.videos()


def _run_post_receipts(conn, config):
    """``queue_receipt.run_post_receipts`` for this pass; an observer, so whatever
    goes wrong is reported and never fails the drain or touches a delivery."""
    from ...publishing.post_receipt_store import ReceiptRun
    from .queue_receipt import run_post_receipts

    try:
        return run_post_receipts(conn, config)
    except Exception as exc:  # noqa: BLE001 -- an observer must never fail the drain
        logger.exception("dispatch-queue: post receipts failed; continuing")
        return ReceiptRun(errors=[f"receipts: not run ({type(exc).__name__}: {exc})"])


def _confirm_live(conn, config, routed) -> None:
    """One ``confirm_scheduled_live`` pass and one ``recheck_published_videos``
    batch per non-dry-run tick (see their docstrings), sharing one lazy client."""
    if "youtube" not in routed:
        logger.info("CONFIRMED_LIVE skipped: youtube is not routed first_party in this run")
        return
    service = _LazyYouTubeService(config)
    try:
        count = confirm_scheduled_live(conn, service)
    except Exception as exc:  # noqa: BLE001 -- dispatch already ran; the next tick retries
        logger.warning("CONFIRMED_LIVE failed: %s: %s", type(exc).__name__, exc)
    else:
        logger.info("CONFIRMED_LIVE count=%d", count)
    try:
        gone = recheck_published_videos(conn, service)
    except Exception as exc:  # noqa: BLE001 -- the next tick asks again
        logger.warning("PUBLISHED_RECHECK failed: %s: %s", type(exc).__name__, exc)
        return
    logger.info("PUBLISHED_RECHECK missing_remote=%d", gone)


def build_pack_reconciler(config):
    """``(list_videos(cursor), permalink_for)`` for ``reconcile_packed``.

    Pack mode runs the drain with an empty TikTok token on purpose; only this
    best-effort reconcile fetches real credentials, and raises when they are
    unusable so the caller can skip it."""
    from ...publishing.tiktok_adapter import list_videos, query_creator_info
    from ...publishing.tiktok_auth import get_valid_tiktok_credentials

    token = get_valid_tiktok_credentials(Path(config.seo.credentials_dir))["access_token"]
    username = query_creator_info(token).get("creator_username") or ""

    def list_page(cursor=None):
        return list_videos(token, cursor=cursor)

    def permalink_for(post_id: str) -> str:
        # Canonical URL from the handle, never the utm-tagged share_url.
        return f"https://www.tiktok.com/@{username}/video/{post_id}"

    return list_page, permalink_for


def build_tiktok_reconciler(config, routed):
    """``(poll, permalink_for)`` for ``reconcile_awaiting_manual``, or None
    when TikTok is not routed first_party.

    Kept out of ``publishing/dispatch.py`` deliberately: that module knows
    about the queue and nothing about any platform's API, and this is where
    the TikTok credentials are already being decrypted.
    """
    if "tiktok" not in routed:
        return None

    from ...publishing.tiktok_adapter import (
        TikTokPollTimeoutError,
        poll_publish_status,
        query_creator_info,
    )
    from ...publishing.tiktok_auth import get_valid_tiktok_credentials

    token = get_valid_tiktok_credentials(Path(config.seo.credentials_dir))["access_token"]
    # One lookup for the whole pass; the handle is the same for every row.
    username = query_creator_info(token).get("creator_username") or ""

    def poll(publish_id: str):
        # max_attempts=1: the shipped default is 10 with backoff, ~3 minutes
        # of sleeping, and it RAISES when nothing terminal arrives -- which is
        # the normal answer for a draft still sitting in the inbox. One
        # request, and a timeout means "still parked", not an error.
        try:
            return poll_publish_status(token, publish_id, max_attempts=1)
        except TikTokPollTimeoutError:
            return {}

    def permalink_for(post_id: str) -> str:
        # The canonical URL, NOT the share_url `video/list` hands back: that
        # one carries utm_campaign=tt4d_open_api&utm_source=<client key>, and
        # the client key does not belong in a user-visible column.
        return f"https://www.tiktok.com/@{username}/video/{post_id}"

    return poll, permalink_for


def _build_youtube_comments_service(config):
    """An authenticated YouTube Data API v3 client for
    ``youtube_comments.drain_first_comments``. Same credential path as
    ``cli.handlers.comments.run_comments_pull`` -- the upload adapter's
    OAuth token, not a separate one."""
    from googleapiclient.discovery import build

    from ...pipeline._yt_creds import load_youtube_credentials
    from ...pipeline.drive_phases.youtube_uploader import _build_credentials_obj

    creds = _build_credentials_obj(load_youtube_credentials(Path(config.seo.credentials_dir)))
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def build_ig_media_scanner(config):
    """``recent_media(limit)`` for ``reconcile_awaiting_ig``: the Instagram
    adapter's account media listing. Decrypts the Meta credentials, so the
    caller builds it only when Instagram is routed first_party."""
    from ...publishing.instagram_adapter import InstagramReelsAdapter
    from ...publishing.meta_auth import load_meta_credentials

    adapter = InstagramReelsAdapter(load_meta_credentials(Path(config.seo.credentials_dir)))
    return adapter.list_recent_media


def _reel_day_public(link: str) -> bool:
    """Is the reel's journal day public on the site now (a draft or unread day holds it)."""
    from ...publishing.day_reels import journal_day_public

    return journal_day_public(link)


def _reel_slot_for(config=None):
    """Where a day reel released late moves: the next free brand slot after its photo
    post's gap (``day_reel_schedule.late_slot_finder``), the photo post's time read from
    Meta when the spool has no row (this config's credentials, read only when asked)."""
    from ...publishing.day_reel_live import build_photo_post_lookup
    from ...publishing.day_reel_schedule import late_slot_finder

    if config is None:
        return late_slot_finder()
    return late_slot_finder(
        meta_live=build_photo_post_lookup(lambda: Path(config.seo.credentials_dir))
    )


def build_reel_live_lookup(config):
    """The day reel already-live lookup for this config's accounts (day_reel_live)."""
    from ...publishing.day_reel_live import build_live_lookup

    return build_live_lookup(lambda: Path(config.seo.credentials_dir))


def book_day_reel_slots(conn, config, now: str) -> None:
    """Before the drain: book the slot of each day reel queued ahead of its day's photo
    post (``queue_time.book_day_reels``), reading the photo post's time from the spool,
    then Meta, then the owner's stated time. Never fails the pass."""
    from ...publishing.day_reel_live import build_photo_post_lookup
    from ...publishing.day_reel_schedule import booking_slot_finder

    find = booking_slot_finder(
        meta_live=build_photo_post_lookup(lambda: Path(config.seo.credentials_dir))
    )
    for line in queue_time.book_day_reels(conn, now, find):
        print(f"day reel: {line}")
    cleared = queue_time.clear_public_day_alerts(conn, queue_time.site_day_public)
    if cleared:
        print(f"day reel: {cleared} 'day not public' alert(s) cleared (the day is public)")


def record_and_push_missed_slots(conn, late, errors, data_dir=None, now=None) -> int:
    """Record this pass's missed slots (``queue_time.after_drain``), journal each one as
    a ``delivery_slot_missed`` incident, and push every unpushed one to the phone, each
    its own push. Returns how many pushes went out."""
    from ...publishing.dispatch import _write_delivery_incident

    now = now or datetime.now(timezone.utc).isoformat()
    queue_time.after_drain(
        conn,
        now,
        before=late,
        errors=errors,
        journal=lambda row, text: _write_delivery_incident(
            row, now, SLOT_MISSED_INCIDENT_KIND, text, None
        ),
    )
    sent = push_queue_alerts(conn, data_dir)
    problem = notify.destination_problem()
    unsent = len(queue_time.to_push(conn)) if problem else 0
    if unsent:  # on the pass's own error lines: the cron log and its summary count say it
        errors.append(f"notify: {unsent} alert(s) not pushed: {problem}")
    return sent


#: The incident a missed slot is journaled as (``health`` lists it).
SLOT_MISSED_INCIDENT_KIND = "delivery_slot_missed"


def push_queue_alerts(conn, data_dir=None) -> int:
    """Push each alert the phone has not had (``queue_time.to_push``: a missed slot, a
    photo post time that can't be read or is a day late, a reel re-rendered after its
    approval, a day not public for an approved reel), one push per alert (its own
    outbox key), so a second one is never swallowed by an earlier push of the same hold."""

    def send(alert) -> bool:
        event = "queue_slot_missed" if alert["kind"] == queue_time.SLOT_MISSED else "queue_alert"
        return notify._deliver(  # noqa: SLF001 -- the outbox's own retry/backoff
            data_dir,
            "queue_alert",
            str(alert["id"]),
            lambda: notify.notify(
                event,
                {
                    "kind": alert["kind"],
                    "project": alert["project"],
                    "short_index": alert["short_index"],
                    "slot_at": alert["slot_at"],
                    "platforms": alert["platforms"],
                    "cause": alert["cause"],
                },
                alert["reason"],
            ),
        )

    return queue_time.push_alerts(conn, send)


def push_token_expiry_alerts(config, data_dir=None, now=None) -> int:
    """Push the week-ahead warning for each publishing token near its expiry; returns how
    many went out (``publishing.token_expiry_warning``)."""
    from ...publishing import token_expiry_warning

    base = Path(data_dir) if data_dir is not None else console_data_dir()

    def send(key: str, text: str) -> bool:
        return notify._deliver(  # noqa: SLF001 -- the outbox's own retry/backoff
            data_dir,
            "token_expiry",
            key,
            lambda: notify.notify("token_expiry", {"token": key.split("|")[0]}, text),
        )

    credentials_dir = getattr(getattr(config, "seo", None), "credentials_dir", None)
    return token_expiry_warning.push_token_expiry_warnings(
        base,
        send,
        now=now,
        credentials_dir=Path(credentials_dir) if credentials_dir else None,
    )


def push_day_reel_holds(conn, data_dir=None) -> int:
    """Push each day-reel hold whose reason the phone has not had yet; returns how
    many went out. A push that did not go out stays due for the next pass."""
    from ...publishing import day_reel_gate

    sent = 0
    for hold in day_reel_gate.holds_to_push(conn):
        digest = hashlib.sha256(hold["reason"].encode("utf-8")).hexdigest()[:16]
        key = f"{hold['project']}#{digest}"
        delivered = notify._deliver(  # noqa: SLF001 -- the outbox's own retry/backoff
            data_dir,
            "day_reel",
            key,
            lambda hold=hold: notify.notify(
                "day_reel_held", {"project": hold["project"]}, hold["reason"]
            ),
        )
        if delivered:
            day_reel_gate.mark_pushed(conn, hold["project"], hold["reason"])
            sent += 1
    return sent


def push_day_reel_nudges(conn, data_dir=None, now=None) -> int:
    """Warn the phone that a queued day reel still needs its Approve: on the first pass
    that sees it, and once more when its slot is two hours off. Marked only when
    delivered, so an unsent warning stays due; returns how many went out."""
    from ...publishing import day_reel_gate

    now = now or datetime.now(timezone.utc)
    if isinstance(now, str):
        now = datetime.fromisoformat(now.replace("Z", "+00:00"))
    sent = 0
    for nudge in day_reel_gate.nudges_to_push(conn, now):
        delivered = notify._deliver(  # noqa: SLF001 -- the outbox's own retry/backoff
            data_dir,
            "day_reel",
            f"{nudge['project']}#approve-{nudge['kind']}",
            lambda nudge=nudge: notify.notify(
                "day_reel_held", {"project": nudge["project"]}, nudge["text"]
            ),
        )
        if delivered:
            day_reel_gate.mark_nudged(conn, nudge["project"], nudge["kind"], now.isoformat())
            sent += 1
    return sent


def _meta_comment_factories(config, routed):
    """platform -> lazy zero-arg factory building the Graph adapter that posts
    that platform's first comments. Only routed platforms; credentials load
    (SOPS decrypt) only when a comment is actually due."""

    def _meta(config):
        from ...publishing.meta_auth import load_meta_credentials

        return load_meta_credentials(Path(config.seo.credentials_dir))

    factories = {}
    if "instagram" in routed:
        from ...publishing.instagram_adapter import InstagramReelsAdapter

        factories["instagram"] = lambda: InstagramReelsAdapter(_meta(config))
    if "facebook" in routed:
        from ...publishing.facebook_adapter import FacebookReelsAdapter

        factories["facebook"] = lambda: FacebookReelsAdapter(_meta(config))
    return factories


def _plan_fallback_dirs(config):
    """Where a moved publish plan may be: the queue's own dir, then the output dir."""
    storage = getattr(getattr(config, "seo", None), "storage_path", None)
    return tuple(Path(d) for d in (storage, gms_output_dir()) if d)


def _post_reel_stories(conn, config, routed, *, clients=None, alert=None, surfaces=None):
    """The recurring story pass (``meta_surfaces.post_stories``): each published day
    reel's stories, and each recorded photo post's (``meta_surfaces.photo_contents``,
    posted first by the photo delivery's ``story=`` step), for the routed Meta
    platforms the brand's ``surfaces: reel:`` / ``photo:`` lists. A ``pipeline``
    story is posted once and read back (one alert when it does not read back or
    fails again), an ``auto`` one (Facebook's own reel card) only checked. The
    operator's hold stops it; any failure is said here and never fails the drain."""
    from ...operator_hold import publish_hold
    from ...publishing import meta_surfaces
    from ...publishing.queue import pause_for_auth

    try:
        surfaces = surfaces or meta_surfaces.brand_surfaces()
        # ``surfaces: reel:``: a story posted here (``pipeline``) or only
        # checked (``auto``: Facebook's own card for every reel).
        platforms = [
            p
            for p in ("facebook", "instagram")
            if p in routed and any(meta_surfaces.STORY[p] in surfaces[t] for t in ("reel", "photo"))
        ]
        # A paused platform (a refused token among the reasons) is left alone.
        paused = {r[0] for r in conn.execute("SELECT platform FROM platform_pauses")}
        platforms = [p for p in platforms if p not in paused]
        if not platforms:
            return None
        now = datetime.now(timezone.utc)

        def _alert(line):
            print(f"  error: {line}")
            if alert is not None:
                alert(line)
            else:
                notify.notify("meta_auto_share_on", {}, line)

        contents = _reel_story_contents(
            conn,
            load_publish_plan,
            now=now,
            fallback_dirs=_plan_fallback_dirs(config),
            on_unreadable=lambda key, line: meta_surfaces.note_plan_unreadable(
                conn, key, line, _alert, now
            ),
        )
        contents += meta_surfaces.photo_contents(conn, now)
        if not contents:
            return None
        held = publish_hold()
        if held:
            print(f"  error: stories held: {held}")
            return None
        if clients is None:
            from ...publishing.meta_auth import load_meta_credentials

            credentials = load_meta_credentials(Path(config.seo.credentials_dir))
            from ...publishing.meta_story_clients import (
                FacebookStoryClient,
                InstagramStoryClient,
            )

            makers = {"facebook": FacebookStoryClient, "instagram": InstagramStoryClient}
            clients = {p: makers[p](credentials) for p in platforms}

        result = meta_surfaces.post_stories(
            conn,
            contents,
            surfaces=surfaces,
            clients={p: c for p, c in clients.items() if p in platforms},
            alert=_alert,
            now=lambda: datetime.now(timezone.utc),
            pause=lambda platform, exc: pause_for_auth(conn, platform, exc),
        )
    except Exception as exc:  # noqa: BLE001 -- a story pass never fails the drain
        print(f"  error: stories: not attempted ({exc.__class__.__name__}: {exc})")
        return None
    if result.posted or result.already_live or result.waiting or result.held:
        print(
            f"stories: posted={result.posted} already_live={result.already_live} "
            f"waiting={result.waiting} held={len(result.held)}"
        )
    for line in result.held:
        print(f"  error: {line}")
    return result


def _reel_story_contents(conn, load_plan, now=None, *, fallback_dirs=(), on_unreadable=None):
    """Each video post whose Facebook or Instagram feed delivery is confirmed
    published, with what its stories need. Owner, 2026-12-04, widened 2026-12-05:
    every Facebook and Instagram post and reel gets its stories, every time, so no
    project name selects here: day reels, ``queue enqueue-asset`` reels and
    long-form Shorts alike. Photo deliveries are left out by their upload kind (the
    photo ledger, ``meta_surfaces.photo_contents``, owns them), never by name. A
    post is published only after the owner's approval (that gate sits before
    dispatch), so its story inherits it. A post whose publish plan cannot be read is
    reported and left out; the others are still listed. With ``now`` (the hourly
    pass), a post whose every feed post went live more than
    ``meta_surfaces.STORY_LIFETIME`` ago is left out before its plan is read: its
    story window is closed (Dec 7 2026: a Sep 10 reel's missing plan was reported
    every hour). ``queue share-story`` passes no ``now`` and still finds any post."""
    from ...publishing import meta_surfaces
    from ...publishing.post_receipt import PHOTO_UPLOAD_KINDS
    from ...publishing.story_variant import story_video

    rows = conn.execute(
        "SELECT project_name, short_index, platform, platform_post_id, published_at, "
        "sidecar_path, first_comment_text, permalink, upload_kind FROM deliveries WHERE shadow=0 "
        "AND status='published' AND platform IN ('facebook','instagram') "
        "AND (platform_post_id IS NOT NULL OR permalink IS NOT NULL) "
        "AND published_at IS NOT NULL ORDER BY id"
    ).fetchall()
    grouped = {}
    for project, index, platform, post_id, published_at, sidecar, comment, link, kind in (
        tuple(r) for r in rows
    ):
        live = meta_surfaces._when(published_at)
        if live is None or kind in PHOTO_UPLOAD_KINDS:
            continue
        entry = grouped.setdefault(
            (project, int(index or 0)),
            dict(feed={}, sidecar=sidecar, texts=[], hand_closed=[]),
        )
        if post_id is None:
            # Closed as already-posted / live elsewhere: only the link is known, so the
            # story pass reads the live post (id, time) from the account's feed.
            entry["hand_closed"].append(platform)
            post_id = link
        entry["feed"][platform] = meta_surfaces.FeedPost(str(post_id), live)
        entry["sidecar"] = entry["sidecar"] or sidecar
        if comment:
            entry["texts"].append(comment)
    contents = []
    for (project, index), entry in grouped.items():
        if now is not None and all(
            now - feed.live_at > meta_surfaces.STORY_LIFETIME for feed in entry["feed"].values()
        ):
            continue  # story window closed: never read, never reported
        key = project
        try:
            sidecar = resolve_plan_path(project, entry["sidecar"], fallback_dirs)
            shorts = load_plan(sidecar).shorts
            record = next(s for s in shorts if getattr(s, "short_index", index) == index)
            if record is not shorts[0]:  # the plan's first short keeps the bare project key
                key = f"{project}#{index}"
        except Exception as exc:  # noqa: BLE001 -- one bad plan never stops the others' stories
            line = f"stories: {project}#{index} skipped ({exc.__class__.__name__}: {exc})"
            if on_unreadable is not None:
                on_unreadable(f"{project}#{index}", line)
            else:
                print(f"  error: {line}")
            continue
        if str(getattr(record, "format", "") or "") in ("photo", "carousel"):
            continue  # a photo post: the photo ledger posts its story
        payloads = record.payloads
        texts = list(entry["texts"])
        for payload, attr in ((payloads.facebook, "description"), (payloads.instagram, "caption")):
            if payload is not None and getattr(payload, attr):
                texts.append(getattr(payload, attr))
        try:
            # Owner, 2026-12-06: the feeds keep the full reel; a story of a reel past
            # 60 s gets the same reel sped up (story_variant), never cut or skipped.
            # Made from the Instagram rendition (at most 1080x1920, 30 fps, 24 Mbps),
            # never the master: the coast reel's 2160x3840 60 fps 83 Mbps master died
            # at rupload with ProcessingFailedError on all 23 story tries (2026-12-05/06).
            story_path, story_seconds = story_video(
                ensure_instagram_rendition(Path(record.media.path)),
                float(record.media.duration_seconds),
            )
        except Exception as exc:  # noqa: BLE001 -- one reel's story never stops the others'
            print(f"  error: stories: {project}#{index} story version not made "
                  f"({exc.__class__.__name__}: {exc})")  # fmt: skip
            continue
        contents.append(
            meta_surfaces.Content(
                key=key,
                kind="video",
                feed=entry["feed"],
                hand_closed=tuple(entry["hand_closed"]),
                match_texts=tuple(texts),
                video_path=story_path,
                video_seconds=story_seconds,
            )
        )
    return contents


def _pause_tiktok_for_auth(conn, exc: BaseException) -> None:
    """Pause TikTok for a refused or unrefreshable token, once: a platform
    already paused keeps its first ``paused_at``, which ``health check``
    reports as when the block began."""
    if not is_platform_paused(conn, "tiktok"):
        detail = pause_for_auth(conn, "tiktok", exc)
        print(f"tiktok: paused, access token refused: {detail}")


def _build_routed_handlers(conn, loader, config, routed, *, worker_id="adapter"):
    """Construct adapters only for routed platforms — credentials are
    decrypted through SOPS, so an unrouted platform must not pay that cost
    or fail the whole drain when its credentials are absent."""
    from ...publishing.meta_auth import load_meta_credentials

    youtube: Optional[Tuple[object, object]] = None
    instagram: Optional[Tuple[object, object]] = None
    facebook: Optional[Tuple[object, object]] = None
    tiktok: Optional[Tuple[object, object]] = None
    instagram_photo: Optional[Tuple[object, object]] = None
    facebook_photo: Optional[Tuple[object, object]] = None

    if "youtube" in routed:
        from ...pipeline.drive_phases.youtube_uploader import YouTubeUploader
        from ...publishing.youtube_adapter import YouTubeShortsAdapter

        youtube = (
            YouTubeShortsAdapter(YouTubeUploader(), config, worker_id=worker_id),
            _media_path,
        )

    if "instagram" in routed or "facebook" in routed:
        meta = load_meta_credentials(Path(config.seo.credentials_dir))
        # The config's own site_root, not a module-level fallback — so a
        # second brand's config actually reaches the image_url deriver and
        # verifier. With no ``photos.site_root`` configured there is no site
        # to derive public image URLs from: photo adapters stay unconfigured
        # while the video adapters remain available.
        try:
            site_root = config.photos.resolve_site_root()
        except ConfigError:
            photos_ready = False
        else:
            photos_ready = True
            photo_loader = _photo_image_url_loader(site_root)
        if "instagram" in routed:
            from ...publishing.instagram_adapter import (
                InstagramReelsAdapter,
                InstagramShortsAdapter,
            )
            from ...publishing.photo_adapter import PhotoCarouselAdapter
            from ...publishing.photo_graph_client import MetaPhotoGraphClient

            # The *ShortsAdapter wraps the *ReelsAdapter (the queue-aware
            # layer over the raw Graph client); it does NOT take credentials.
            instagram = (
                InstagramShortsAdapter(InstagramReelsAdapter(meta), worker_id=worker_id),
                _music_reader(config, "instagram", _instagram_media_path),
            )
            # A routed platform gets a photo/carousel handler
            # too, so a format=photo/carousel row isn't left with
            # skipped_no_handler just because a video route exists.
            if photos_ready:
                instagram_photo = (
                    PhotoCarouselAdapter(
                        MetaPhotoGraphClient(meta, site_root=site_root),
                        "instagram",
                        worker_id=worker_id,
                    ),
                    photo_loader,
                )
        if "facebook" in routed:
            from ...publishing.facebook_adapter import (
                FacebookReelsAdapter,
                FacebookShortsAdapter,
            )

            facebook = (
                FacebookShortsAdapter(FacebookReelsAdapter(meta), worker_id=worker_id),
                _music_reader(config, "facebook", _verified_path),
            )
            # MetaPhotoGraphClient targets ig_user_id and Instagram endpoints.
            # A Facebook label on PhotoCarouselAdapter cannot change that target.
            # Leave Page photos unrouted until a Page-specific client exists;
            # build_handlers guards photo rows from falling into the Reel route.

    if "tiktok" in routed:
        from ...publishing.handlers import TikTokCredentials
        from ...publishing.tiktok_auth import TikTokAuthError, get_valid_tiktok_credentials

        # Pack mode never calls TikTok: a dead TikTok token must not stop the
        # pass that drains every other platform.
        if resolve_tiktok_mode() == "pack":
            creds = {"access_token": ""}
        else:
            try:
                creds = get_valid_tiktok_credentials(Path(config.seo.credentials_dir))
            except TikTokAuthError as exc:
                # No token, so no TikTok handler this pass; every other
                # platform still drains. An expired refresh token pauses
                # TikTok (its rows stay queued, ``health check`` names it);
                # any other refresh failure leaves its rows to
                # ``skipped_no_handler`` on the summary line.
                creds = None
                if is_auth_blocked(exc):
                    _pause_tiktok_for_auth(conn, exc)
                else:
                    print(f"tiktok: skipped for this pass ({exc})")
        if creds is not None:
            tiktok = (
                TikTokCredentials(
                    access_token=creds["access_token"],
                    audit_approved=bool(
                        getattr(config.drive, "publishing_tiktok_audit_approved", False)
                    ),
                ),
                _read_tiktok_media,
            )

    return build_handlers(
        conn,
        loader,
        worker_id=worker_id,
        youtube=youtube,
        instagram=instagram,
        facebook=facebook,
        tiktok=tiktok,
        tiktok_rendition_path_loader=_tiktok_rendition_path,
        instagram_photo=instagram_photo,
        facebook_photo=facebook_photo,
    )
