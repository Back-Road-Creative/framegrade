"""GoMoveShift command-line interface package.

This package replaces the monolithic ``cli.py`` module.  All public names
that were importable from ``gomoveshift.cli`` in the old layout are
re-exported here so that existing tests and call-sites continue to work
without modification.
"""

import sys

# Re-export config helper that some handlers reference via the old module path
from ..config import get_config
from .handlers.analysis import cmd_analyze, cmd_find_stops, cmd_process, cmd_scan
from .handlers.catalog_classify import cmd_catalog_classify
from .handlers.catalog_fetch import cmd_catalog_fetch, cmd_catalog_retire_title
from .handlers.catalog_inventory import cmd_catalog_inventory
from .handlers.cleanup import cmd_cleanup
from .handlers.clip_claims import cmd_clip_claims
from .handlers.comments import cmd_comments
from .handlers.console import cmd_console
from .handlers.day_reels import cmd_day_reels
from .handlers.dispatch_queue import cmd_dispatch_queue
from .handlers.doctor import cmd_doctor
from .handlers.drive import cmd_drive
from .handlers.enqueue_asset import cmd_enqueue_asset
from .handlers.enqueue_plan import cmd_enqueue_plan
from .handlers.health import cmd_health
from .handlers.ingest import cmd_batch, cmd_ingest
from .handlers.journal_day import (
    cmd_journal_captions,
    cmd_journal_day,
    cmd_journal_secret,
    cmd_used_media,
)
from .handlers.library_hygiene import cmd_library_hygiene
from .handlers.llm_check import cmd_llm_check
from .handlers.metrics import cmd_metrics
from .handlers.narrate import cmd_narrate
from .handlers.photos import cmd_photos
from .handlers.pipeline import cmd_pipeline
from .handlers.platform_decline import cmd_platform_decline
from .handlers.post_anomaly import cmd_post_anomaly
from .handlers.privacy_road import cmd_privacy_road
from .handlers.pub_status import cmd_publishing_status
from .handlers.publish_journal import cmd_publish_journal
from .handlers.queue_recover import cmd_queue
from .handlers.reconcile_playlists import cmd_reconcile_playlists
from .handlers.reel_audio import cmd_reel_audio
from .handlers.rehearse import cmd_drill, cmd_rehearse
from .handlers.review_set import cmd_review_set
from .handlers.route_story_film import cmd_route_story_film
from .handlers.route_story_prepare import cmd_route_story_prepare
from .handlers.route_story_proof import cmd_route_story_proof
from .handlers.route_story_verify import cmd_route_story_verify
from .handlers.schedule import cmd_schedule
from .handlers.spend import cmd_spend
from .handlers.status import cmd_status
from .handlers.sync_site import cmd_sync_site
from .handlers.upload import cmd_upload
from .handlers.youtube_auth import cmd_youtube_auth
from .parser import _build_parser
from .tmux import is_in_tmux, launch_in_tmux, tmux_available

__all__ = [
    # Entry point
    "main",
    "_build_parser",
    # tmux helpers (tested directly)
    "is_in_tmux",
    "tmux_available",
    "launch_in_tmux",
    # Command handlers
    "cmd_analyze",
    "cmd_batch",
    "cmd_cleanup",
    "cmd_console",
    "cmd_comments",
    "cmd_drive",
    "cmd_find_stops",
    "cmd_ingest",
    "cmd_metrics",
    "cmd_photos",
    "cmd_pipeline",
    "cmd_platform_decline",
    "cmd_post_anomaly",
    "cmd_process",
    "cmd_dispatch_queue",
    "cmd_queue",
    "cmd_rehearse",
    "cmd_drill",
    "cmd_review_set",
    "cmd_day_reels",
    "cmd_journal_captions",
    "cmd_journal_day",
    "cmd_llm_check",
    "cmd_spend",
    "cmd_journal_secret",
    "cmd_narrate",
    "cmd_reel_audio",
    "cmd_used_media",
    "cmd_enqueue_asset",
    "cmd_enqueue_plan",
    "cmd_catalog_classify",
    "cmd_catalog_inventory",
    "cmd_catalog_fetch",
    "cmd_catalog_retire_title",
    "cmd_publishing_status",
    "cmd_publish_journal",
    "cmd_clip_claims",
    "cmd_reconcile_playlists",
    "cmd_privacy_road",
    "cmd_route_story_prepare",
    "cmd_route_story_proof",
    "cmd_route_story_verify",
    "cmd_route_story_film",
    "cmd_scan",
    "cmd_health",
    "cmd_schedule",
    "cmd_status",
    "cmd_sync_site",
    "cmd_upload",
    "cmd_library_hygiene",
    "cmd_doctor",
    "cmd_youtube_auth",
]


# ── Command dispatch table ──────────────────────────────────────────────


_COMMAND_MAP = {
    "analyze": cmd_analyze,
    "process": cmd_process,
    "server": None,  # handled inline — lightweight
    "console": cmd_console,
    "scan": cmd_scan,
    "pipeline": cmd_pipeline,
    "drive": cmd_drive,
    "upload": cmd_upload,
    "cleanup": cmd_cleanup,
    "comments": cmd_comments,
    "find-stops": cmd_find_stops,
    "ingest": cmd_ingest,
    "batch": cmd_batch,
    "photos": cmd_photos,
    "publish-journal": cmd_publish_journal,
    "dispatch-queue": cmd_dispatch_queue,
    "queue": cmd_queue,
    "rehearse": cmd_rehearse,
    "drill": cmd_drill,
    "review-set": cmd_review_set,
    "enqueue-plan": cmd_enqueue_plan,
    "enqueue-asset": cmd_enqueue_asset,
    "day-reels": cmd_day_reels,
    "journal-day": cmd_journal_day,
    "journal-captions": cmd_journal_captions,
    "journal-secret": cmd_journal_secret,
    "used-media": cmd_used_media,
    "spend": cmd_spend,
    "llm-check": cmd_llm_check,
    "reel-audio": cmd_reel_audio,
    "narrate": cmd_narrate,
    "publishing-status": cmd_publishing_status,
    "catalog-classify": cmd_catalog_classify,
    "catalog-inventory": cmd_catalog_inventory,
    "catalog-fetch": cmd_catalog_fetch,
    "catalog-retire-title": cmd_catalog_retire_title,
    "metrics": cmd_metrics,
    "platform-decline": cmd_platform_decline,
    "post-anomaly": cmd_post_anomaly,
    "reconcile-playlists": cmd_reconcile_playlists,
    "clip-claims": cmd_clip_claims,
    "privacy-road": cmd_privacy_road,
    "route-story-prepare": cmd_route_story_prepare,
    "route-story-proof": cmd_route_story_proof,
    "route-story-verify": cmd_route_story_verify,
    "route-story-film": cmd_route_story_film,
    "health": cmd_health,
    "schedule": cmd_schedule,
    "status": cmd_status,
    "sync-site": cmd_sync_site,
    "library-hygiene": cmd_library_hygiene,
    "doctor": cmd_doctor,
    "youtube-auth": cmd_youtube_auth,
}


def _cmd_server(args, config):
    """Start the web UI server (kept inline because it's tiny)."""
    import logging

    import uvicorn

    from ..web import create_app
    from ..web.app import _assert_localhost_only
    from .logging_setup import configure_logging

    # Wire centralized logging so unattended
    # server runs don't drop INFO output. Without this, uvicorn-only logging
    # leaves the rest of the GMS package silent.
    configure_logging(
        verbose=getattr(args, "verbose", False),
        log_file=getattr(args, "log_file", None),
        json_log=getattr(args, "log_json", False),
    )

    # Refuse non-loopback bind unless --allow-remote was passed.
    allow_remote = getattr(args, "allow_remote", False)
    _assert_localhost_only(args.host, allow_remote=allow_remote)

    config.web_ui.host = args.host
    config.web_ui.port = args.port

    # Widen CORS only when the operator explicitly opted into a remote bind.
    app = create_app(config, allow_remote=allow_remote)

    logger = logging.getLogger(__name__)
    logger.info("Starting GoMoveShift web UI at http://%s:%s", args.host, args.port)
    uvicorn.run(app, host=args.host, port=args.port)

    return 0


def main():
    """Main CLI entry point."""
    import os

    from . import from_recipe

    parser = _build_parser()
    # ``drive --from-recipe``: the recipe's argv and env replace the command line BEFORE
    # parsing, so every later stage-dir lookup sees the env the original run had.
    try:
        argv, env, recipe_path = from_recipe.expand(sys.argv[1:], environ=os.environ)
    except from_recipe.FromRecipeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if recipe_path is not None:
        os.environ.update(env)
        shown = " ".join(f"{k}={v}" for k, v in sorted(env.items())) or "(default stage cache)"
        print(f"Relaunching from recipe {recipe_path} with {shown}", flush=True)
    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        return 1

    # A render or a post on an install older than the newest release refuses here,
    # before any work (release_guard: 2026-12-05, renders ran on v0.3.221 for hours
    # while v0.3.222..v0.3.226 shipped).
    from .. import release_guard

    refused = release_guard.main_gate(args)
    if refused is not None:
        return refused

    # A render always wins (note 200): a heavy side job runs under the gate, which refuses
    # it while a render runs and stops it the moment one starts; a render that takes no GPU
    # lock claims the box here, stopping any side job first (at most its grace).
    from .. import heavy_jobs

    kind = heavy_jobs.command_kind(args)
    if kind == "side" and not heavy_jobs.in_side_job():
        return heavy_jobs.run_supervised(
            [sys.executable, "-m", "gomoveshift", *argv], label=heavy_jobs.command_label(args)
        )
    claim = (
        heavy_jobs.claim_for_render(heavy_jobs.command_label(args)) if kind == "render" else None
    )
    try:
        return _dispatch(args)
    finally:
        heavy_jobs.release_render_claim(claim)


def _dispatch(args):
    """Run the parsed command's handler."""
    config = get_config()
    # Push operator-resolved cadence into schedule_constants so every
    # downstream lazy-import reader (state_invariants, quality_gates,
    # scheduler, longform_metadata, content_ledger) sees the ~/.config
    # override instead of the DriveConfig defaults snapshot at import
    # time. Without this, a Friday override in
    # ~/.config/gomoveshift/config.yaml loads into Config correctly but
    # state_invariants still reads the module-level Wed default and
    # crashes with StateInvariantError.
    from ..pipeline import schedule_constants as _schedule_constants

    _schedule_constants.apply_config(config)

    # Special-case server (too small for its own handler module)
    if args.command == "server":
        return _cmd_server(args, config)

    handler = _COMMAND_MAP.get(args.command)
    if handler is not None:
        return handler(args, config)

    return 0


if __name__ == "__main__":
    sys.exit(main())
