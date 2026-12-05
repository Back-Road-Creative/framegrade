"""``gomoveshift health check`` -- detect stuck or failed pipeline states (detection only)."""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

from ...health import launch, run_check
from ...health.heal import register_recipe, run_heal
from ...health.store import (
    code_sha,
    default_data_root,
    default_incidents_dir,
    load_all,
    utc_iso,
    write_row,
)


def cmd_health(args, config) -> int:
    root = Path(args.data_root) if args.data_root else default_data_root()
    incidents_dir = (
        Path(args.incidents_dir)
        if getattr(args, "incidents_dir", None)
        else default_incidents_dir(root)
    )
    jobs_dir_arg = getattr(args, "jobs_dir", None)  # `sync-short-text` has no such option
    jobs_dir = Path(jobs_dir_arg) if jobs_dir_arg else root / "logs" / "jobs"
    if args.health_command == "gpu-queue":
        return _cmd_gpu_queue()
    if args.health_command == "heal":
        return _cmd_heal(args, config, root, jobs_dir, incidents_dir)
    if args.health_command == "backlog":
        return _cmd_backlog(args, config, root, jobs_dir, incidents_dir)
    if args.health_command == "publish":
        return _cmd_publish(args, config, root, jobs_dir, incidents_dir)
    if args.health_command == "sync-short-text":
        return _cmd_sync_short_text(config, incidents_dir)
    result = run_check(
        config,
        incidents_dir=incidents_dir,
        jobs_dir=jobs_dir,
        code_root=Path(args.code_root) if args.code_root else root,
        staging_sha=args.staging_sha,
        ledger_path=getattr(args, "ledger_path", None),
        stages_root=getattr(args, "stages_root", None),
    )
    if args.json:
        print(json.dumps(result["incidents"], indent=2, sort_keys=True))
    else:
        for row in result["incidents"]:
            print(f"[{row['kind']}] {row['key']}")
        print(
            f"{len(result['incidents'])} open incident(s); {len(result['new'])} new, "
            f"{len(result['pushed'])} pushed, {len(result['resolved'])} resolved, "
            f"{result['unreadable']} unreadable"
        )
        for note in result["notes"]:
            print(f"note: {note}")
    return 1 if result["incidents"] else 0


def _cmd_gpu_queue() -> int:
    from ...pipeline.orchestrator_lock import gpu_queue_status

    status = gpu_queue_status()
    for state, held in [("running", [status["holder"]]), ("sharing", status["shares"])]:
        for h in filter(None, held):
            print(f"{state:8} pid {h.get('pid')}")
    for rank, w in enumerate(status["waiting"], 1):
        print(f"{rank:<8} {w.get('label') or 'pid ' + str(w.get('pid'))}  "
              f"posts {w.get('post_at') or 'unknown'}  waiting")  # fmt: skip
    if not any((status["holder"], status["shares"], status["waiting"])):
        print("The GPU is idle and nothing is waiting.")
    return 0


def _cmd_sync_short_text(config, incidents_dir) -> int:
    from ...health.short_text_sync import run_short_text_sync

    result = run_short_text_sync(config, incidents_dir=incidents_dir)
    for c in result["changes"]:
        if c.status in ("changed", "reconciled", "refused"):
            print(
                f"sync-short-text: {c.status} delivery {c.delivery_id} "
                f"{c.project_name}#{c.short_index}: {c.reason or c.new_title!r}"
            )
    if result["crashed"]:
        print(f"sync-short-text: CRASHED: {result['crashed']}")
    for key in result["resolved"]:
        print(f"sync-short-text: resolved {key}")
    print(
        f"sync-short-text: {result['changed']} changed, {result['refused']} refused, "
        f"{len(result['new'])} new incident(s), {len(result['pushed'])} pushed, "
        f"{len(result['resolved'])} resolved"
    )
    return result["exit"]


def _cmd_heal(args, config, root, jobs_dir, incidents_dir) -> int:
    if not getattr(args, "recipe", None):
        return _run_heal(args, config, root, jobs_dir, incidents_dir, None)
    if not args.dry_run:
        return _run_heal(
            args, config, root, jobs_dir, incidents_dir, _register(args, incidents_dir)
        )
    with tempfile.TemporaryDirectory() as scratch:  # a dry run registers nowhere real
        shadow = Path(scratch)
        for row in load_all(incidents_dir)[0]:
            write_row(shadow, row)
        return _run_heal(args, config, root, jobs_dir, shadow, _register(args, shadow))


def _register(args, incidents_dir):
    return register_recipe(incidents_dir, args.recipe, now_iso=utc_iso(time.time())) or ""


def _run_heal(args, config, root, jobs_dir, incidents_dir, only_key) -> int:
    if only_key == "":
        print(f"refused: no readable resume.json at {args.recipe}")
        return 2
    result = run_heal(
        only_key=only_key,
        incidents_dir=incidents_dir,
        jobs_dir=jobs_dir,
        code_root=Path(args.code_root) if args.code_root else root,
        config=config,
        mirror_sha=args.staging_sha,
        dry_run=args.dry_run,
    )
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        for key in result["would_launch"]:
            print(f"would launch: {key}")
        for att in result["attempts"]:
            print(f"{att['action']}: {att['key']} - {att['reason']}")
        print(
            f"{len(result['launched'])} launched, {len(result['would_launch'])} would launch, "
            f"{len(result['outcomes'])} outcome(s) pushed"
        )
        for note in result["notes"]:
            print(f"note: {note}")
    return 0


def _cmd_publish(args, config, root, jobs_dir, incidents_dir) -> int:
    from datetime import datetime, timezone

    from ...health import publish

    store, cadence = publish.open_schedule_store(config)
    if store is None:
        print("refused: schedule.sqlite3 does not exist; nothing to publish")
        return 2
    result = publish.run_publish(
        project=args.project, region=args.region, store=store, cadence=cadence,
        stages_root=args.stages_root, code_root=Path(args.code_root) if args.code_root else root,
        jobs_dir=jobs_dir, now=datetime.now(timezone.utc), dry_run=args.dry_run,
        lead_hours=args.lead_hours,
        expect_sha=args.expect_sha,
        incidents_dir=incidents_dir,
    )  # fmt: skip
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        for step in result["steps"]:
            print(f"step: {step}")
        if result.get("argv"):
            print("argv: " + " ".join(result["argv"]))
        print(f"{result['action']}: {result['reason']}")
    return 2 if result["action"] == "refused" else 0


def _stages_fallback_roots(args) -> list:
    """``--stages-fallback-root`` flags, else ``GMS_STAGES_FALLBACK_ROOTS``, else the pipeline's
    own cache home (where an unrouted drive stages anyway); never ``--stages-root`` itself."""
    import os  # noqa: PLC0415

    from ...paths import gms_cache_home  # noqa: PLC0415

    roots = getattr(args, "stages_fallback_root", None)
    if not roots:
        env = os.environ.get("GMS_STAGES_FALLBACK_ROOTS", "")
        roots = [Path(p) for p in env.split(os.pathsep) if p] if env else [gms_cache_home()]
    own = os.path.realpath(args.stages_root)
    return [Path(r) for r in roots if os.path.realpath(r) != own]


def _queue_db(config):
    """The social queue a stage release asks (``stage_owners.remeasure_holds``); ``None`` only
    for a config with no ``seo`` section (a real ``Config`` always has one)."""
    storage = getattr(getattr(config, "seo", None), "storage_path", None)
    return Path(storage) / "social_queue.sqlite3" if storage else None


def _cmd_backlog(args, config, root, jobs_dir, incidents_dir) -> int:
    from datetime import datetime, timezone

    from ...health import publish, stage_owners

    if args.supersede and not args.reason:
        raise SystemExit("health backlog: --supersede needs --reason")
    if getattr(args, "replace_scheduled", False) and not args.supersede:
        raise SystemExit("health backlog: --replace-scheduled needs --supersede")

    code_root = Path(args.code_root) if args.code_root else root
    now = datetime.now(timezone.utc)
    region, rows, drives, slots, known, register, live = launch.load_inputs(
        config, args.region, args.ledger_path, now
    )
    acquire, release = launch.lease_fns(code_root)
    result = launch.run_backlog(
        region=region, rows=rows, drives=drives, free_slots=slots, known_projects=known,
        stages_root=args.stages_root, output_root=args.output_root,
        sources_root=args.sources_root or args.output_root / "_sources", code_root=code_root,
        jobs_dir=jobs_dir, mirror_sha=args.staging_sha or code_sha(code_root), now=now,
        dry_run=args.dry_run, lease_acquire=acquire, lease_release=release,
        preflight=launch.default_preflight, render_gate=launch.config_render_gate(config),
        launcher=launch.default_launcher, register=register, retire=launch.store_retire(config),
        supersede=(args.supersede, args.reason) if args.supersede else None,
        replace_scheduled=bool(getattr(args, "replace_scheduled", False)),
        live_status=launch.default_live_status() if getattr(args, "replace_scheduled", False) else None,  # fmt: skip
        replace_store=launch.default_replace_store(config), ledger_live_projects=live,
        horizon_h=launch.render_horizon_h(config),
        latest_version=launch.cached_latest_version(root / launch.LATEST_VERSION_CACHE_NAME),
        incidents_dir=incidents_dir, stage_owners=stage_owners.default_owners(),
        stages_fallback_roots=_stages_fallback_roots(args),
        release_list=stage_owners.release_list_path(root),
        queue_db=_queue_db(config),
        failed_relaunch=launch.FailedRelaunch(
            incidents_dir, args.stages_root,
            fingerprint_fn=launch.default_fingerprint_fn(config, code_root), now=now,
            dry_run=args.dry_run,
        ),
        publish=publish.backlog_publisher(
            config, region=region, stages_root=args.stages_root, code_root=code_root,
            jobs_dir=jobs_dir, now=now, incidents_dir=incidents_dir,
        ),
    )  # fmt: skip
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        for skip in result["skipped"]:
            print(f"skipped {skip['project']}: {skip['reason']}")
        for bad in result.get("failed_audits", []):
            print(f"failed audit {bad['project']}: {bad['reason']}")
        for bad in result.get("publish_refusals", []):
            print(f"publish retry refused {bad['project']}: {bad['reason']}")
        verb = "would supersede" if args.dry_run else "superseded"  # a dry run moves nothing
        for move in result.get("supersede", {}).get("moves", []):
            print(f"{verb} {move['from']} -> {move['to']}")
        retired, held = ("would retire", "would hold") if args.dry_run else ("retired", "held")
        for gone in result.get("retired", []):
            print(f"{retired} {gone['project']}: {gone['reason']}")
        for stages in result.get("held", []):
            print(f"{held} {stages} ({launch.HOLD_NAME})")
        for row in result.get("storage", []):
            state = "ok" if row["ok"] else "SHORT"
            print(f"storage dev {row['device']}: {row['free_gb']:.1f} GB free, need "
                  f"{row['need_gb']:.1f} GB [{state}] ({'; '.join(row['uses'])})")  # fmt: skip
        roots = result.get("stage_roots", {})
        verb = "would list" if args.dry_run else "listed"
        for name in roots.get("listed", []):
            print(f"{verb} stage root {name} for release (owner record expired)")
        for name in roots.get("held", []):
            print(f"kept stage root {name}: a queued Short may still need its route re-measured")
        for name in roots.get("unowned", []):
            print(f"unowned stage root {name}: no backlog row and no owner record")
        if result.get("storage_bound"):
            print(f"bound: {result['storage_bound']}")
        print(f"{result['action']}: {result['reason']}")
    return launch.exit_code(result)
