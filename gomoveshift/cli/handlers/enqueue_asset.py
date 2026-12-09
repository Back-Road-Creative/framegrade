"""Handler for ``gomoveshift enqueue-asset``.

The standalone-asset door onto the delivery queue: a route-story film,
a photo export, or any other Waypost product with no drive run behind it
goes through here rather than ``enqueue-plan``. See
``docs/social-publishing-queue.md`` ("Standalone assets").

Dry-run by default, matching ``enqueue-plan``/``dispatch-queue``: without
``--apply`` nothing is written. ``--apply`` additionally requires
``--confirm <hash>`` to equal the review hash computed from the CURRENT
title/description/tags/file; a mismatch refuses rather than spooling stale
content.
"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from ...publishing import (
    day_reel_request_alerts,
    day_reel_schedule,
    platform_limits,
    queue_time,
)
from ...publishing import (
    refusals as refusal_list,
)
from ...publishing.asset_plan import (
    build_asset_sidecar,
    is_reel,
    owner_privacy_attestation,
    write_asset_bundle,
)
from ...publishing.day_reel_gate import chat_evidence
from ...publishing.enqueue_from_plan import enqueue_from_plan_sidecar
from ...publishing.media_fingerprint import (
    MediaVerificationError,
    fingerprint_media,
    verify_media,
)
from ...publishing.plan_io import load_publish_plan
from ...publishing.queue import open_queue_db


def _load_metadata(args) -> dict:
    """Metadata from ``--metadata <json>`` (expected shape:
    ``title, description, tags[], recording_date``) or from the individual
    ``--title``/``--description``/``--tag`` flags. ``recording_date``
    defaults to the date portion of ``--at`` when not supplied."""
    if args.metadata:
        try:
            raw = json.loads(Path(args.metadata).read_text(encoding="utf-8"))
        except OSError as exc:
            raise SystemExit(f"Error: --metadata unreadable: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise SystemExit(f"Error: --metadata is not valid JSON: {exc}") from exc
        title = raw.get("title")
        description = raw.get("description", "")
        tags = raw.get("tags") or []
        recording_date = raw.get("recording_date") or args.at[:10]
    else:
        title = args.title
        description = args.description or ""
        tags = args.tag or []
        recording_date = args.at[:10]
    if not title:
        raise SystemExit(
            "Error: a title is required -- pass --title or --metadata with a 'title' key."
        )
    return {
        "title": title,
        "description": description,
        "tags": list(tags),
        "recording_date": recording_date,
    }


def _load_privacy_attestation(receipt_path) -> dict | None:
    if not receipt_path:
        return None
    try:
        raw = json.loads(Path(receipt_path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise SystemExit(f"Error: --receipt unreadable: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Error: --receipt is not valid JSON: {exc}") from exc
    return raw.get("privacy")


def confirm_hash(
    reviewed_plan_hash: str,
    caption: str | None,
    facebook_caption: str | None,
    chosen_slot: str | None = None,
) -> str:
    """What ``--confirm`` must match: the record's review hash, and, when the post
    text is given whole (``--caption``/``--facebook-caption``), that text too, so a
    caption changed after review is refused like any other change. With neither,
    it is the record's hash unchanged. A slot picked here (``--at`` omitted) is covered
    too, so an apply a day later, after the slot moved, is refused."""
    if caption is None and facebook_caption is None and chosen_slot is None:
        return reviewed_plan_hash
    canonical = json.dumps(
        {
            "reviewed_plan_hash": reviewed_plan_hash,
            "caption": caption,
            "facebook_caption": facebook_caption,
            **({"chosen_slot": chosen_slot} if chosen_slot is not None else {}),
        },
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _refuse(refusals: "list[str]", text: str) -> None:
    """Print a refusal and keep it for the one push this run sends."""
    print(text)
    refusals.append(text.removeprefix("Error: "))


def _push_refusals(video: Path, refusals: "list[str]") -> None:
    """One push for the whole run, through the day reels' alert channel (never fails the run)."""
    if not refusals:
        return
    text = f"enqueue-asset {video.name} was refused and will not post: " + "; ".join(refusals)
    try:
        sender = day_reel_request_alerts.notify_sender()
        sender({"name": video.name, "path": f"enqueue-asset-{video.name}"}, text)
    except Exception as exc:  # noqa: BLE001 -- an alert never changes the exit code
        print(f"enqueue-asset alert push failed: {type(exc).__name__}: {exc}")


def _next_free_slot(config) -> str:
    """The slot the scheduler picks (the day reels' own ``reel_slot``): the first brand
    shorts hour from now that no queued reel holds, as UTC ISO-8601."""
    conn = open_queue_db(config.seo.storage_path)
    try:
        taken = day_reel_schedule.taken_slots(conn)
    finally:
        conn.close()
    now = _now()
    slot = day_reel_schedule.reel_slot(now, now, day_reel_schedule.default_cadence(), None, taken)
    return slot.isoformat()


def cmd_enqueue_asset(args, config) -> int:
    video = Path(args.video).resolve()
    refusals: "list[str]" = []
    try:
        return _enqueue_asset(args, config, video, refusals)
    finally:
        _push_refusals(video, refusals)


_MEDIA_KEYS = ("path", "size_bytes", "duration_seconds", "width", "height", "codec", "sha256")


@dataclass
class Preflight:
    """Every refusal ``enqueue-asset`` would make before it writes or queues anything,
    and what the checks built on the way (reused by the run, never built twice)."""

    faults: "list[refusal_list.Fault]" = field(default_factory=list)
    metadata: "dict | None" = None
    privacy_attestation: "dict | None" = None
    required: dict = field(default_factory=dict)
    doc: "dict | None" = None
    review: str = ""


def enqueue_asset_preflight(args, video: Path, chosen_slot: bool = False) -> Preflight:
    """The one list of ``enqueue-asset``'s refusals, every check run (none stops the
    rest): the metadata, the owner's words and platform choice, the receipt, the file and
    its platforms (:func:`build_asset_sidecar`), the render receipt that proves a reel's
    place line and site text, each platform's length and size limit
    (:mod:`platform_limits`) and, with ``--apply``, the review hash. Reads the file; writes
    nothing and never opens the queue. ``args.at`` is set."""
    found = Preflight()
    add = found.faults.append
    try:
        found.metadata = _load_metadata(args)
    except SystemExit as exc:
        add(refusal_list.Fault(
            str(exc.code).removeprefix("Error: "),
            "pass --title (or --metadata with a title and valid JSON)",
        ))  # fmt: skip
    owner_reviewed = bool(getattr(args, "privacy_owner_reviewed", False))
    if owner_reviewed and not getattr(args, "approved_in_chat", None):
        add(refusal_list.Fault(
            "--privacy-owner-reviewed needs --approved-in-chat with the owner's words.",
            "add --approved-in-chat 'chat message <id> by owner at <time>: \"<words>\"'",
        ))  # fmt: skip
    if owner_reviewed and args.receipt:
        add(refusal_list.Fault(
            "--privacy-owner-reviewed replaces a detector record; drop --receipt.",
            "pass --receipt or --privacy-owner-reviewed, not both",
        ))  # fmt: skip
    receipt_ok = True
    try:
        found.privacy_attestation = _load_privacy_attestation(args.receipt)
    except SystemExit as exc:
        receipt_ok = False
        add(refusal_list.Fault(
            str(exc.code).removeprefix("Error: "),
            "pass --receipt <the render's short_01.receipt.json>",
        ))  # fmt: skip
    owner_platforms = getattr(args, "owner_platforms", None)
    if owner_platforms is not None:
        # The owner named these platforms for this reel in a chat: a reel sent to fewer
        # than all three passes only with the owner's own words, never free text.
        try:
            chat_evidence(owner_platforms)
        except ValueError as exc:
            add(refusal_list.Fault(
                str(exc), "pass --owner-platforms in exactly that form, or drop it"
            ))  # fmt: skip
        else:
            found.required = {"required_platforms": tuple(args.platform)}

    media = None
    if found.metadata and receipt_ok:
        try:
            found.doc = build_asset_sidecar(
                video,
                title=found.metadata["title"],
                description=found.metadata["description"],
                tags=found.metadata["tags"],
                recording_date=found.metadata["recording_date"],
                platforms=args.platform,
                scheduled_at_utc=args.at,
                display_timezone=args.display_timezone,
                privacy_attestation=found.privacy_attestation,
                caption=getattr(args, "caption", None),
                facebook_caption=getattr(args, "facebook_caption", None),
                place_gate=False,  # listed below, with the other faults, not first
                **found.required,
            )
            media = found.doc["shorts"][0]["media"]
        except (ValueError, FileNotFoundError, RuntimeError) as exc:
            add(refusal_list.Fault(
                str(exc),
                "name a readable video, and --platform facebook, instagram and youtube "
                "(fewer only with the owner's --owner-platforms)",
            ))  # fmt: skip
    if media is None:
        try:
            fp = fingerprint_media(video)
            media = {k: getattr(fp, k) for k in _MEDIA_KEYS}
        except (ValueError, FileNotFoundError, RuntimeError) as exc:
            if not any(str(exc) in f.what for f in found.faults):
                add(refusal_list.Fault(str(exc), "name a readable video file"))
    if media is None:
        return found
    shown = SimpleNamespace(**media)
    if is_reel(shown):
        from ...publishing.asset_reel_place import reel_place_problem

        problem = reel_place_problem(shown.path, shown.duration_seconds, shown.sha256)
        if problem:
            add(refusal_list.Fault(
                f"a reel needs a measured county place line and the site text; {problem}",
                "render it with 'day-reels render-clip' and enqueue that exact short_01.mp4 "
                "with its short_01.receipt.json beside it (a hand trim or re-encode has none)",
            ))  # fmt: skip
    for line in platform_limits.media_violations(args.platform, shown):
        add(refusal_list.Fault(
            line, "drop that platform from --platform, or cut a file that fits",
            kind=refusal_list.LIMIT, code=2,
        ))  # fmt: skip
    if found.doc is not None:
        record = found.doc["shorts"][0]
        found.review = confirm_hash(
            record["reviewed_plan_hash"],
            getattr(args, "caption", None),
            getattr(args, "facebook_caption", None),
            args.at if chosen_slot else None,
        )
        if (
            args.apply
            and args.confirm != found.review
            and not (
                getattr(args, "check", False) and chosen_slot  # the slot is picked at run time
            )
        ):
            add(refusal_list.Fault(
                "content changed since review -- the current review hash does not match "
                "--confirm.",
                "re-run without --apply to see the current hash, then re-apply with it",
                code=2,
            ))  # fmt: skip
    return found


def _enqueue_asset(args, config, video: Path, refusals: "list[str]") -> int:
    check = bool(getattr(args, "check", False))
    chosen_slot = False
    if not args.at:
        if check:  # --check never opens the queue: the slot is picked when the run is real
            args.at = _now().isoformat()
        else:
            try:
                args.at = _next_free_slot(config)
            except Exception as exc:  # noqa: BLE001 -- no slot is a refusal, never a guess
                _refuse(refusals, f"Error: no publish slot could be chosen: {exc}")
                return 1
        chosen_slot = True
    found = enqueue_asset_preflight(args, video, chosen_slot)
    if check:
        if not found.faults:
            print("ready")
            return refusal_list.EXIT_READY
        print(f"not ready: {len(found.faults)} fault(s)")
        for line in refusal_list.lines(found.faults):
            print(f"  {line}")
        return refusal_list.EXIT_FAULTS
    if found.faults:
        if all(f.kind == refusal_list.LIMIT for f in found.faults) and found.doc:
            return _refuse_over_limit(
                args, config, found.doc["shorts"][0], [f.what for f in found.faults]
            )
        for fault in found.faults:
            _refuse(refusals, f"Error: {fault.line()}")
        return max(f.code for f in found.faults)
    doc, review = found.doc, found.review
    privacy_attestation = found.privacy_attestation
    owner_reviewed = bool(getattr(args, "privacy_owner_reviewed", False))
    owner_platforms = getattr(args, "owner_platforms", None)
    record = doc["shorts"][0]
    media = record["media"]
    over = platform_limits.media_violations(args.platform, SimpleNamespace(**media))
    if over:
        return _refuse_over_limit(args, config, record, over)
    if owner_reviewed:
        # Bound to the exact file fingerprinted above: a changed render no longer matches.
        privacy_attestation = owner_privacy_attestation(media["sha256"], args.approved_in_chat)
        print("  privacy: owner reviewed (no detector record), bound to this file's sha256")

    print(f"Asset: {video}")
    if chosen_slot:
        print(f"  slot: {args.at} (next free slot by the brand schedule; pass --at to override)")
    print(
        f"  media: {media['width']}x{media['height']} {media['codec']} {media['duration_seconds']:.1f}s"
    )
    if owner_platforms is not None:
        print(f"  platforms: {', '.join(args.platform)}, chosen by the owner: {owner_platforms}")
    for platform in args.platform:
        payload = record["payloads"][platform]
        print(f"  {platform}: {payload}")
    print(f"review hash: {review}")

    if not args.apply:
        print("\nDRY RUN - nothing was written. Re-run with --apply --confirm <hash>.")
        return 0

    # Resolved: the drain runs from the service directory, so a relative plan path
    # stored on the row is unreadable there and the item is held at its slot.
    bundle_dir = (Path(args.bundle_dir) if args.bundle_dir else video.parent).resolve()
    sidecar_path, _attestation_path = write_asset_bundle(bundle_dir, doc, privacy_attestation)

    try:
        verify_media(load_publish_plan(sidecar_path).shorts[0])
    except MediaVerificationError as exc:
        _refuse(refusals, f"Error: {exc}")
        return 1

    conn = open_queue_db(config.seo.storage_path)
    try:
        result = enqueue_from_plan_sidecar(
            conn,
            sidecar_path,
            shadow=bool(args.shadow),
            route=queue_time.HAND,
            await_approval=bool(getattr(args, "await_approval", False)),
            approved_in_chat=getattr(args, "approved_in_chat", None),
            day_public=queue_time.site_day_public,
        )
    except (queue_time.QueueCheckRefusedError, ValueError) as exc:
        _refuse(refusals, f"Error: {exc}")
        return 2
    finally:
        conn.close()

    suffix = " (SHADOW - can never publish)" if args.shadow else ""
    print(
        f"\nenqueued={result.enqueued_count} already_present={result.already_present_count}{suffix}"
    )
    for project_name, short_index, platform, delivery_id in result.enqueued:
        print(f"  id={delivery_id} platform={platform}")
    for project_name, short_index, reason in result.refused:
        print(f"  refused: {project_name} short {short_index}: {reason}")
        refusals.append(f"{project_name} short {short_index}: {reason}")
    print_checks(result.checks)
    # A refusal wrote no row; exiting 0 would read as success to a script or the console.
    if result.refused and not result.enqueued:
        _refuse(refusals, "Error: nothing was enqueued -- the plan was refused (reason above).")
        return 3
    return 0


def _refuse_over_limit(args, config, record: dict, over: "list[str]") -> int:
    """The file breaks a chosen platform's limit: nothing is queued, every violation is
    listed, and (with ``--apply``) the owner's phone hears it once through the queue's
    alert push. Dropping that platform from ``--platform`` lets the file queue."""
    print("Error: not queued -- the file is over a chosen platform's limit:")
    for line in over:
        print(f"  {line}")
    print("Drop that platform from --platform, or cut a file that fits.")
    if not args.apply:
        return 2
    from .dispatch_queue import push_queue_alerts

    conn = open_queue_db(config.seo.storage_path)
    try:
        queue_time.ensure_schema(conn)
        queue_time.record_alert(
            conn,
            queue_time.PLATFORM_LIMIT,
            record["project_name"],
            f"{record['project_name']} was refused, not queued: " + "; ".join(over),
            cause="content",
            now=datetime.now(timezone.utc).isoformat(),
            short_index=int(record.get("short_index", 0)),
            slot_at=args.at,
        )
        push_queue_alerts(conn)
    finally:
        conn.close()
    return 2


def print_checks(checks) -> None:
    """One line per queued item's queue-time check: its approval, its alerts, its notes."""
    for check in checks:
        source = check.approval_source or "none yet"
        print(f"  queue check {check.project} short {check.short_index}: approval {source}")
        for alert in check.alerts:
            print(f"    alert recorded: {alert}")
        for problem in check.problems:
            print(f"    held at its slot unless cleared: {problem.reason}")
        for note in check.notes:
            print(f"    note: {note}")


def build_enqueue_asset_argv(
    video: str,
    *,
    platforms,
    at: str,
    title: str,
    description: str,
    confirm: str,
    tags=None,
    display_timezone: str = "",
    receipt: str = "",
    bundle_dir: str = "",
    shadow: bool = False,
) -> "list[str]":
    """Argv for ``gomoveshift enqueue-asset <video> --apply [...]``, matching
    ``cli/parser.py::_add_enqueue_asset_parser`` -- the console's form always
    applies with an operator-supplied confirm hash."""
    argv = [sys.executable, "-m", "gomoveshift", "enqueue-asset", str(video)]
    argv += ["--at", at, "--title", title, "--description", description]
    argv += ["--confirm", confirm, "--apply"]
    for platform in platforms:
        argv += ["--platform", platform]
    for tag in tags or []:
        argv += ["--tag", tag]
    if display_timezone:
        argv += ["--display-timezone", display_timezone]
    if receipt:
        argv += ["--receipt", str(receipt)]
    if bundle_dir:
        argv += ["--bundle-dir", str(bundle_dir)]
    if shadow:
        argv.append("--shadow")
    return argv
