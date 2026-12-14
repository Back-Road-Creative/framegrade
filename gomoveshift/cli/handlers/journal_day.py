"""``gomoveshift journal-day <photos> --notes <file>``: build one journal day.

The journey slug and day number come from ``--trip``/``--day``, or from the
site's ``journal-trips.json`` and the photos' capture dates; the facts file from
``--facts``, or ``verified-facts.md`` beside the notes.

Dry run by default: writes the picks folder, captions and review page under
``--out`` and publishes nothing. ``--apply`` saves the day straight to the
website through the signed journal API (the signing key comes from
``GMS_JOURNAL_SECRET``, else the ``journal_secret`` entry of the SOPS file
``journal_secret.json.enc`` beside the Drive token, which ``journal-secret`` stores); the media
bridge then finds the saved day on the site and drafts its Facebook AND Instagram
photo posts for the phone approval, as the phone journal's save does. With
``--reel-video``, ``--apply`` also leaves the day's reel for the next
``day-reels`` run, which posts it to Facebook, Instagram and YouTube (or only the
``--reel-platform`` ones) with the day link as the first comment. See ``docs/journal-day.md``.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from ... import llm_guard, spend

SOPS_ENTRY = "journal_secret"  # the entry name in the SOPS file


def journal_secret_path() -> Path:
    """``GMS_JOURNAL_SECRET_ENC``, else ``journal_secret.json.enc`` beside the
    pipeline's Drive token (same directory, same age keys)."""
    raw = os.environ.get("GMS_JOURNAL_SECRET_ENC", "").strip()
    if raw:
        return Path(raw).expanduser()
    from ...pipeline import uploader

    return Path(uploader.DEFAULT_TOKEN_ENC).parent / "journal_secret.json.enc"


def journal_secret() -> str:
    """The journal API signing key: ``GMS_JOURNAL_SECRET`` if set, else the
    ``journal_secret`` entry of the SOPS file. Empty when neither has it, and
    ``site.JournalClient`` then refuses before anything is sent."""
    env = os.environ.get("GMS_JOURNAL_SECRET", "").strip()
    if env:
        return env
    path = journal_secret_path()
    if not path.exists():
        return ""
    from ...pipeline.uploader import sops_decrypt_json

    return str(sops_decrypt_json(path).get(SOPS_ENTRY, "")).strip()


def cmd_journal_secret(args, config=None) -> int:
    """Store the journal signing key once, SOPS-encrypted for the same age keys
    as the Drive token. Reads it from the terminal without echo (or stdin when
    piped); never prints it."""
    import getpass
    import sys

    from ...pipeline import uploader
    from ...pipeline._yt_creds import sops_age_recipients

    path = journal_secret_path()
    if args.check:
        try:
            ok = bool(journal_secret())
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"journal key: not readable ({exc})")
            return 1
        print(f"journal key: {'set' if ok else 'missing'} ({path})")
        return 0 if ok else 1
    source = getattr(args, "from_file", None)
    if source:
        # A file another Windows account saved (e.g. C:\\Users\\Public), so the key
        # never goes through a chat or a terminal; it is removed once stored.
        key = Path(source).read_text(encoding="utf-8-sig").strip()
    elif sys.stdin.isatty():
        key = getpass.getpass("Journal signing key (JOURNAL_SECRET): ")
    else:
        key = sys.stdin.readline()
    key = key.strip()
    if not key or any(c.isspace() for c in key):
        print("ERROR: no key given (or it has spaces); nothing was stored")
        return 2
    recipients = sops_age_recipients(Path(uploader.DEFAULT_TOKEN_ENC)) or None
    uploader.sops_encrypt_json({SOPS_ENTRY: key}, path, age_recipients=recipients)
    print(f"journal key: stored in {path}")
    if source:
        try:
            Path(source).unlink()
            print(f"journal key: removed {source}")
        except OSError as exc:
            print(f"warning: could not remove {source} ({exc}); delete it by hand")
            return 5
    return 0


FACTS_NAME = "verified-facts.md"  # a journey's own facts file, beside its notes


def _notes_paths(args) -> list[Path]:
    """``--notes``, given once or more (a notes file, a transcript, or a folder of
    transcripts)."""
    given = args.notes if isinstance(args.notes, (list, tuple)) else [args.notes]
    return [Path(p) for p in given]


def _facts_path(args) -> Path | None:
    if args.facts:
        return Path(args.facts)
    first = _notes_paths(args)[0]
    beside = first.parent / FACTS_NAME
    if first.is_dir() and (first / FACTS_NAME).is_file():
        beside = first / FACTS_NAME  # a folder of transcripts may hold it
    return beside if beside.is_file() else None


def _trip_and_day(site, args) -> tuple[str, int, str]:
    """``(slug, day, how)``: as given, else from the site's trip list and the
    photos' capture dates. Raises ``site.JournalError`` saying what to pass. When
    the list is read, the journey's own time zone is kept (``args.trip_zone``)."""
    if args.trip and args.day:
        return args.trip, args.day, ""
    from ...journal_day import photos as ph

    dates = set()  # capture times; each becomes a date in the trip's time zone
    for path in ph.list_photos(Path(args.photos)):
        taken = ph.read_capture_time(path)
        if taken:
            dates.add(taken)
    trips_text = site.fetch_trips(args.origin)
    trip, day = site.resolve_trip_day(trips_text, args.trip, dates, args.day)
    args.trip_zone = site.trip_zone_name(trips_text, trip)
    return trip, day, "from the site's trip list and the photos' dates"


def _early_reel_check(args) -> None:
    """The reel flags that need no file, network or model, checked first (owner,
    2026-12-07: a quote with no ``--reel-quote-source`` was refused only after the day
    was saved on the site). Raises ``ValueError``; the late checks stay as well."""
    text = " ".join((getattr(args, "reel_quote", None) or "").split())
    if text and getattr(args, "reel_quote_source", None) is None:
        raise ValueError(
            "--reel-quote needs --reel-quote-source (the record from "
            "'python -m gomoveshift.publishing.reel_quote pick'): a quote is shown "
            "only verified, attributed and within its rights"
        )
    stills = list(getattr(args, "reel_stills", None) or [])
    if stills and getattr(args, "reel_video", None):
        raise ValueError("--reel-stills and --reel-video: give one reel, not two")
    if stills and getattr(args, "reel_video_id", None):
        raise ValueError("--reel-stills and --reel-video-id: give one reel, not two")
    seconds = getattr(args, "reel_seconds", None)
    if seconds is not None and not (math.isfinite(seconds) and seconds > 0):
        raise ValueError(f"--reel-seconds must be a positive number (got {seconds})")


def _retitle_kept_draft(args, out: Path) -> tuple[Path | None, str]:
    """``--retitle``: put the new heading in the kept draft's ``post.txt`` (first line),
    ``run.json`` (``draft.heading``) and ``review.json``, with no model call. Returns
    ``(picks folder, "")`` or ``(None, why not)``."""
    heading = " ".join((args.retitle or "").split()).lstrip("#").strip()
    if not heading:
        return None, "--retitle needs the new heading"
    run_path = out / "run.json"
    try:
        run = json.loads(run_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        run = None
    draft = run.get("draft") if isinstance(run, dict) else None
    folders = sorted(out.glob("* post picks")) if out.is_dir() else []
    if not isinstance(draft, dict) or len(folders) != 1 or not (folders[0] / "post.txt").is_file():
        return (
            None,
            f"--retitle: no kept draft in {out} (run.json draft and one '<date> post picks')",
        )
    picks = folders[0]
    old = str(draft.get("heading", ""))
    post = (picks / "post.txt").read_text(encoding="utf-8").split("\n")
    post[0] = f"# {heading}"
    (picks / "post.txt").write_text("\n".join(post), encoding="utf-8")
    draft["heading"] = heading
    run_path.write_text(json.dumps(run, indent=2, ensure_ascii=False), encoding="utf-8")
    review_path = picks / "review.json"
    if review_path.is_file():
        review = json.loads(review_path.read_text(encoding="utf-8"))
        review["changes"] = [
            [op, heading if old and words == old else words]
            for op, words in review.get("changes") or []
        ]
        review_path.write_text(json.dumps(review, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"retitled: {old!r} -> {heading!r} (post.txt, run.json, review.json; no model call)")
    return picks, ""


def _retitle(args, site, build) -> int:
    if not (args.out or args.day):
        print("ERROR: --retitle needs --out (the folder of the run) or --day")
        return 2
    out = Path(args.out) if args.out else Path(args.photos).parent / f"journal-day-{args.day}"
    picks, why = _retitle_kept_draft(args, out)
    if picks is None:
        print(f"ERROR: {why}")
        return 2
    if not args.apply:
        print("dry run: nothing published. Run again with --apply to save the new heading.")
        return 0
    try:
        args.trip, args.day, _ = _trip_and_day(site, args)
    except site.JournalError as exc:
        print(f"ERROR: {exc}")
        return 2
    kept = SimpleNamespace(picks=picks, picked=[], errors=[], warnings=[], draft=None)
    return _report(build, site, args, out, kept)


def _choose_llm(args) -> None:
    """Which CLI runs each model step (``--llm`` over ``GMS_LLM``, Claude by default).
    Refuses an unknown step or provider, or a chosen CLI not on PATH, before any work."""
    from ... import llm_cli

    flags = getattr(args, "llm", None)
    args.llm_choice = llm_cli.resolve(flags, os.environ)
    if any(str(f).partition("=")[0].strip().lower() == "captions" for f in flags or []):
        raise ValueError(
            "--llm captions=...: journal-day writes no photo captions; "
            "pick the captions model with 'photos generate --llm captions=PROVIDER'"
        )
    steps, ai = [], getattr(args, "ai", "none")
    if ai == "api" and args.llm_choice["draft"] != llm_cli.DEFAULT:
        raise ValueError(
            f"--ai api drafts with the Claude API client, which cannot run "
            f"draft={args.llm_choice['draft']}; use --ai claude-cli to pick that provider "
            "(the API path never calls another vendor)"
        )
    if ai != "none":
        if not getattr(args, "no_research", False):
            steps.append("research")
        if ai == "claude-cli":
            steps.append("draft")
    llm_cli.require(args.llm_choice, steps)
    args.agy_credits = None
    if any(args.llm_choice.get(step) == llm_guard.WRITER for step in steps):
        result = llm_guard.check(llm_guard.WRITER)  # free commands only, before any model call
        if not result["ready"]:
            raise _WriterWaitError(result)
        args.agy_credits = result["credits"]


_WriterWaitError = llm_guard.WriterWaitError


def _verify_credits(args) -> int:
    """After an Antigravity run: read ``/credits`` again. A changed balance means the run
    may have been charged, so its Antigravity ledger lines are marked not counted and the
    run reports an error (1); else 0."""
    before = getattr(args, "agy_credits", None)
    if before is None:
        return 0
    from ...journal_day import build

    now, why = llm_guard.read_credits()
    if now == before:
        return 0
    note = (
        f"credits changed {before} -> {now}" if now is not None else f"credits unreadable ({why})"
    )
    try:
        use = build.journal_use(args.trip, args.day)
        spend.void_run(use, note, getattr(args, "agy_check", None))
    except Exception as exc:  # never replace the build's own error with this one
        print(f"ERROR: Antigravity {note} during the run; its ledger lines were NOT voided ({exc})")
        return 1
    print(f"ERROR: Antigravity {note} during the run; its ledger lines are marked not counted")
    return 1


def cmd_journal_day(args, config=None) -> int:
    # Lazy: the CLI imports every handler at start-up.
    from ...journal_day import build, site, transcripts
    from ...journal_day import used_media as um

    try:
        _early_reel_check(args)
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 2
    if getattr(args, "retitle", None) is not None:
        return _retitle(args, site, build)
    try:
        _choose_llm(args)  # before any photo or model work
        _photos_from_drive(args)
    except _WriterWaitError as wait:
        print(llm_guard.line(wait.args[0]), file=sys.stderr)
        return llm_guard.EXIT_WRITER_WAIT
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"ERROR: {exc}")
        return 2
    notes, notes_warnings = transcripts.day_notes(_notes_paths(args))
    for w in notes_warnings:
        print(f"warning: {w}")
    if not notes.strip() and notes_warnings:
        print("ERROR: --notes: no notes text (every voice-note transcript was left out)")
        return 2
    facts_path = _facts_path(args)
    facts = facts_path.read_text(encoding="utf-8") if facts_path else ""
    try:
        args.trip, args.day, how = _trip_and_day(site, args)
    except site.JournalError as exc:
        print(f"ERROR: {exc}")
        return 2
    if how:
        print(f"journey: {args.trip}, day {args.day} ({how})")
    print(f"facts: {facts_path or 'none'}")
    out = Path(args.out) if args.out else Path(args.photos).parent / f"journal-day-{args.day}"
    hints = {
        "heading": args.heading or "",
        "place": args.place or "",
        "country": args.country or "",
        "region": args.region or "",
        "area": args.area or "",
        "feature": getattr(args, "feature", None) or "",
    }
    site_root = getattr(getattr(config, "photos", None), "site_root", "") or ""
    hints["base_region"], base_how = site.journey_base_region(site_root, args.trip, args.day)
    print(f"journey base county: {hints['base_region'] or 'none'} ({base_how})")
    try:
        _build_options(args)
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 2
    route_failed = False
    try:
        _gazetteer_input(args, config)
        _sights_precheck(args)
        _track_inputs(args, config, out)
        args.route_reel_auto = _route_reel_auto(args, config)
        if args.route_reel_auto:
            args.route_reel = True
            print("route reel: on (photos.route_reel_profile is set and the day has GPX)")
        if getattr(args, "route_reel", False) and not getattr(args, "reel_only", False):
            try:
                _route_reel_inputs(args, config)
            except (ValueError, OSError, RuntimeError) as exc:
                if not args.route_reel_auto:
                    raise
                print(f"ERROR: route reel: {exc}")
                print("blocked: the route reel only; the day goes on")
                args.route_reel, route_failed = False, True
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"ERROR: {exc}")
        return 2
    if getattr(args, "reel_only", False):
        return _reel_only(build, args, out)
    ledger = None if args.no_used_ledger else um.UsedMedia(args.used_ledger)
    try:
        passed = (
            spend.check_passed()
            if getattr(args, "agy_credits", None) is not None
            else contextlib.nullcontext()
        )
        credits_bad = 0
        try:
            with passed as args.agy_check:
                result = _build(build, args, notes, out, facts, hints, ledger, facts_path)
        finally:  # every path re-reads /credits; a raise from _build still propagates
            if getattr(args, "agy_credits", None) is not None:
                credits_bad = _verify_credits(args)
        for walk in result.walks:
            print(f"walk: {walk.sentence()}")
        route = None
        if getattr(args, "route_reel", False) and not result.errors and result.draft:
            route = _route_reel(args, out, result)
            if route is None:
                if not args.route_reel_auto:
                    return 2
                print("blocked: the route reel only; the day goes on")
                route_failed = True
        code = _report(build, site, args, out, result, ledger, route)
        # A refused automatic route reel still fails the run, so it is seen.
        return code or credits_bad or (4 if route_failed else 0)
    finally:
        if ledger is not None:
            ledger.close()


def _track_inputs(args, config, out: Path) -> None:
    """Settle the GPX folder, the Drive GPX files and the day's time zone on ``args``
    (``gpx_dir``, ``gpx_files``, ``time_zone``) and say where each came from."""
    from ...journal_day import track as tk

    zone = getattr(args, "time_zone", None) or ""
    how = "--time-zone"
    if not zone and getattr(args, "trip_zone", ""):
        zone, how = args.trip_zone, "the journey's timezone in the site's trip list"
    tk.zone_named(zone)  # refuse an unknown name before any work
    args.time_zone = zone
    print(
        f"time zone: {zone + ' (' + how + ')' if zone else 'none given (photos need OffsetTimeOriginal)'}"
    )
    gpx_dir = getattr(args, "gpx_dir", None)
    configured = getattr(getattr(config, "photos", None), "gpx_dir", "") or ""
    if gpx_dir is None and configured:
        gpx_dir = Path(configured)
        print(f"gpx: {gpx_dir} (photos.gpx_dir)")
    elif gpx_dir is not None:
        print(f"gpx: {gpx_dir}")
    if gpx_dir is not None and not Path(gpx_dir).is_dir():
        raise ValueError(f"GPX folder {gpx_dir}: not a folder")
    args.gpx_dir = gpx_dir
    args.gpx_files = []
    folder_id = getattr(args, "gpx_drive_folder", None)
    if folder_id:
        args.gpx_files = _gpx_from_drive(args, folder_id, out)


def _readonly_drive(folder_id: str, flag: str, instead: str):
    """``RcloneDrive`` on ``folder_id`` with the read-only day-reels sign-in; raises
    ``ValueError`` naming ``flag`` when the id or the sign-in is missing."""
    from ...publishing.day_reels import RcloneDrive
    from ..handlers.day_reels import _FOLDER_ID, _decrypt, credentials_path

    if not _FOLDER_ID.fullmatch(folder_id or ""):
        raise ValueError(f"{flag} {folder_id!r}: not a Drive folder id")
    path = credentials_path()
    if not path.exists():
        raise ValueError(
            f"{flag}: no read-only Drive sign-in at {path} (run: gomoveshift "
            f"day-reels authorize --folder-id <any folder id>, then Allow); or {instead}"
        )
    creds = _decrypt(path)
    return RcloneDrive(
        folder_id=folder_id,
        token=creds["rclone_token"],
        client_id=creds.get("client_id", ""),
        client_secret=creds.get("client_secret", ""),
    )


def _photos_from_drive(args) -> None:
    """With ``--photos-drive-folder``: copy the ``--photos-date`` photos, full size
    with their EXIF and names, into the (empty) photos folder before anything reads it."""
    from datetime import date as _date

    from ...journal_day import photos_drive
    from ...publishing.day_reels import DriveReadError

    folder_id = getattr(args, "photos_drive_folder", None)
    when = getattr(args, "photos_date", None)
    if not folder_id:
        if when:
            raise ValueError("--photos-date needs --photos-drive-folder")
        return
    if not when:
        raise ValueError("--photos-drive-folder needs --photos-date (the day's YYYY-MM-DD)")
    try:
        day = _date.fromisoformat(when)
    except ValueError:
        raise ValueError(f"--photos-date {when!r}: not a YYYY-MM-DD date") from None
    drive = _readonly_drive(folder_id, "--photos-drive-folder", "copy the photos to the folder")
    try:
        paths, notes = photos_drive.fetch(drive, day, Path(args.photos))
    except DriveReadError as exc:
        raise ValueError(f"photos on Drive: {exc}") from None
    for note in notes:
        print(f"warning: {note}")
    if not paths:
        raise ValueError(f"photos on Drive: none for {day.isoformat()} in folder {folder_id}")
    print(f"photos: {len(paths)} from Drive folder {folder_id} ({day.isoformat()}, full size)")


def _gpx_from_drive(args, folder_id: str, out: Path) -> list:
    """The day's GPX files from the GPSLogger Drive folder, read with the read-only
    day-reels sign-in, copied into ``<out>/gpx-drive/``."""
    from datetime import timezone as _tz

    from ...journal_day import gpx_drive
    from ...journal_day import photos as ph
    from ...journal_day import track as tk
    from ...publishing.day_reels import DriveReadError

    drive = _readonly_drive(
        folder_id, "--gpx-drive-folder", "copy the GPX files to a folder and pass --gpx-dir"
    )
    zone = tk.zone_named(args.time_zone)
    days = set()
    for photo in ph.list_photos(Path(args.photos)):
        taken = ph.read_capture_time(photo)
        if taken is None:
            continue
        days.add((taken.astimezone(zone or _tz.utc) if taken.tzinfo else taken).date())
    try:
        files, notes = gpx_drive.fetch(drive, sorted(days), out / "gpx-drive")
    except DriveReadError as exc:
        raise ValueError(f"GPX on Drive: {exc}") from None
    for note in notes:
        print(f"warning: {note}")
    print(f"gpx: {len(files)} file(s) from Drive folder {folder_id}")
    return files


def _gazetteer_input(args, config) -> None:
    """``--gazetteer``, else ``photos.gazetteer`` (the trip's GeoNames country file):
    the place names for GPS place matching, the region and the route reel's map.
    Raises ``ValueError`` when the one given is not a file."""
    configured = str(getattr(getattr(config, "photos", None), "gazetteer", "") or "").strip()
    if not getattr(args, "gazetteer", None) and configured:
        args.gazetteer = Path(configured)
        print(f"gazetteer: {args.gazetteer} (photos.gazetteer)")
    if getattr(args, "gazetteer", None) and not Path(args.gazetteer).is_file():
        raise ValueError(f"gazetteer {args.gazetteer}: not a file")


def _reel_shots(args) -> list:
    """``--reel-shots``: the JSON list of the reel's shots (start, end, label), checked
    (``reel_sights.parse_shots``); ``[]`` with none."""
    path = getattr(args, "reel_shots", None)
    if not path:
        return []
    from ...publishing import reel_sights

    try:
        rows = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise ValueError(f"--reel-shots {path}: {exc}") from None
    reel_sights.parse_shots(rows, name="--reel-shots")
    return rows


def _sights_precheck(args) -> None:
    """The reel's card words and shots, checked before any model call or render (owner,
    2026-12-06): ``--reel-sights`` never says another time ("coming up") nor names a
    county other than ``--reel-place``'s; with ``--reel-shots`` the card names the shot
    under it and ``--reel-quote-shot`` is a shot the quote fits inside. With no
    ``--reel-place`` the hand-over checks the county against the place the reel gets."""
    from ...publishing import day_reels, reel_sights

    sights = " ".join((getattr(args, "reel_sights", None) or "").split())
    place = getattr(args, "reel_place", None) or ""
    problems = reel_sights.time_word_problems(sights)
    if sights and place.strip():
        problems += reel_sights.sights_place_problems(sights, place=place)
    shots = reel_sights.parse_shots(_reel_shots(args)) if getattr(args, "reel_shots", None) else ()
    if shots and sights:
        problems += reel_sights.card_shot_problems(sights, shots, day_reels.TITLE_CARD_SECONDS)
    if shots:
        problems += day_reels.story_length_problems(shots[-1].end)
    quote_shot = getattr(args, "reel_quote_shot", None) or ""
    quote = getattr(args, "reel_quote", None) or ""
    if shots and quote and not quote_shot:
        problems.append(
            "a reel with --reel-shots names the shot its quote goes over (--reel-quote-shot)"
        )
    if quote_shot:
        if not (shots and quote):
            problems.append("--reel-quote-shot needs --reel-quote and --reel-shots")
        else:
            try:
                reel_sights.quote_start_for(
                    quote_shot, shots, card_seconds=day_reels.TITLE_CARD_SECONDS,
                    gap=day_reels.QUOTE_GAP_SECONDS, seconds=day_reels.QUOTE_SECONDS,
                )  # fmt: skip
            except ValueError as exc:
                problems.append(str(exc))
    if problems:
        raise ValueError("; ".join(problems))


def _route_reel_auto(args, config) -> bool:
    """True when the route reel runs without ``--route-reel``: a raster profile is
    configured (``photos.route_reel_profile``), the day has GPX, and neither
    ``--no-route-reel`` nor ``--reel-only`` was given."""
    if getattr(args, "route_reel", False) or getattr(args, "no_route_reel", False):
        return False
    if getattr(args, "reel_only", False):
        return False
    photos_cfg = getattr(config, "photos", None)
    if not str(getattr(photos_cfg, "route_reel_profile", "") or "").strip():
        return False
    return bool(getattr(args, "gpx_dir", None) or getattr(args, "gpx_files", None))


def _route_reel_inputs(args, config) -> None:
    """Refuse a route reel before the build when a privacy road file is unreadable or
    its raster profile is not configured (the rasters' coverage is checked once the track is read)."""
    from ...journal_day import route_reel as rr

    photos_cfg = getattr(config, "photos", None)
    args.route_reel_zones = rr.privacy_zones(getattr(photos_cfg, "route_reel_privacy_zones", []))
    args.route_reel_roads = rr.privacy_roads(getattr(photos_cfg, "route_reel_privacy_roads", []))
    profile = getattr(args, "route_reel_profile", None) or (
        getattr(photos_cfg, "route_reel_profile", "") or None
    )
    if not profile:
        rr.load_profile(None, "the day's area")  # refuses: no profile configured
    for file in rr.profile_files(Path(profile)):
        rr.load_profile(file, "the day's area")
    args.route_reel_profile = Path(profile)
    if not getattr(args, "gazetteer", None):
        raise ValueError(
            "route reel: no place names to label the map with: set photos.gazetteer to "
            "the trip's GeoNames country file (e.g. IE.txt) or pass --gazetteer"
        )
    if not (getattr(args, "gpx_dir", None) or getattr(args, "gpx_files", None)):
        raise ValueError(
            "--route-reel needs the day's GPX (--gpx-dir, photos.gpx_dir or --gpx-drive-folder)"
        )


def _route_reel(args, out: Path, result):
    """Render the day's route reel (dry run or not); the plan, or None after an
    ERROR line saying why."""
    from datetime import date as _date

    from ...journal_day import regions as rg
    from ...journal_day import route_reel as rr

    draft = result.draft
    area = (
        ", ".join(x for x in (rg.label(draft.country, draft.region), draft.country) if x)
        or "the day's area"
    )
    if args.recording_date:
        day = _date.fromisoformat(args.recording_date)
    else:
        dated = sorted(p.taken for p in result.picked if p.taken)
        day = dated[0].date() if dated else rr.local_day(result.track.points, result.zone)
    try:
        plan = rr.plan(
            out=out,
            track=result.track,
            zone=result.zone,
            day=day,
            photos=result.picked,
            profile_path=args.route_reel_profile,
            zones_config=args.route_reel_zones,
            roads_config=getattr(args, "route_reel_roads", []),
            area=area,
            seconds=getattr(args, "route_reel_seconds", None),
            clip=getattr(args, "route_reel_clip", None),
            allow_photo_skip=getattr(args, "allow_photo_skip", None) or (),
            gazetteer=Path(args.gazetteer) if getattr(args, "gazetteer", None) else None,
        )
        for w in plan.warnings:
            print(f"warning: {w}")
        length = f"{plan.seconds:g} s" if plan.seconds else f"up to {rr.MAX_SECONDS:g} s"
        print(
            f"route reel: rendering {length}, {len(plan.photos)} photos, at "
            f"{rr.WIDTH}x{rr.HEIGHT} to {plan.output}"
        )
        rr.render(plan)
    except rr.RouteReelError as exc:
        print(f"ERROR: {exc}")
        print("blocked: nothing was written for publishing")
        return None
    print(f"route reel: {plan.output} (receipt {plan.receipt.name})")
    return plan


def _reel_quote(args) -> tuple[str, dict | None]:
    """``(words, quote_source)`` for the reel's quote: the record ``reel_quote pick``
    wrote (``--reel-quote-source``), which the gate passed. ``--reel-quote``, when given
    too, must be its words. Raises ``ValueError``: a quote with no source record is
    refused, never shown unattributed or unverified."""
    from ...publishing import reel_quote

    text = " ".join((getattr(args, "reel_quote", None) or "").split())
    path = getattr(args, "reel_quote_source", None)
    if path is None:
        if text:
            raise ValueError(
                "--reel-quote needs --reel-quote-source (the record from "
                "'python -m gomoveshift.publishing.reel_quote pick'): a quote is shown "
                "only verified, attributed and within its rights"
            )
        return "", None
    record = reel_quote.load_record(Path(path))
    if text and text != record["text"]:
        raise ValueError(f"--reel-quote {text!r} is not the record's {record['text']!r}")
    return record["text"], reel_quote.request_source(record)


def _build_options(args) -> dict:
    """The photo reel's and the GPS step's options for ``build.run``. Raises
    ``ValueError`` naming a bad flag."""
    import math

    from ...journal_day import gps

    _reel_quote(args)  # a bad quote stops the run here, before any work

    stills = list(getattr(args, "reel_stills", None) or [])
    if stills and getattr(args, "reel_video", None):
        raise ValueError("--reel-stills and --reel-video: give one reel, not two")
    if stills and getattr(args, "reel_video_id", None):
        raise ValueError("--reel-stills and --reel-video-id: give one reel, not two")
    focus = {}
    if getattr(args, "reel_focus", None):
        from .photos import _parse_reel_focus

        focus = _parse_reel_focus(args.reel_focus, len(stills))
    seconds = getattr(args, "reel_seconds", None)
    if seconds is not None and not (math.isfinite(seconds) and seconds > 0):
        raise ValueError(f"--reel-seconds must be a positive number (got {seconds})")
    if getattr(args, "keep_photos", False) and getattr(args, "keep_all_photos", False):
        from ...journal_day.build import KEEP_BOTH

        raise ValueError(KEEP_BOTH)
    bounds = getattr(args, "gps_bounds", None)
    originals = getattr(args, "gps_originals", None)
    if originals is not None and not Path(originals).is_dir():
        raise ValueError(f"--gps-originals {originals}: not a folder")
    return {
        "reel_stills": stills,
        "reel_focus": focus,
        "reel_seconds": seconds,
        "reel_keep_order": bool(getattr(args, "reel_keep_order", False)),
        "keep_photos": bool(getattr(args, "keep_photos", False)),
        "keep_all_photos": bool(getattr(args, "keep_all_photos", False)),
        "fresh_draft": bool(getattr(args, "fresh_draft", False)),
        "gps_sidecar": getattr(args, "gps_sidecar", None),
        "gps_bounds": gps.parse_bounds(bounds) if bounds else None,
        "gps_originals": originals,
        "gpx_dir": getattr(args, "gpx_dir", None),
        "gpx_files": list(getattr(args, "gpx_files", None) or []),
        "voice_notes": getattr(args, "voice_notes", None),
        "time_zone": getattr(args, "time_zone", None) or "",
    }


def _build(build, args, notes, out, facts, hints, ledger, facts_path=None):
    quote, quote_source = _reel_quote(args)
    return build.run(
        Path(args.photos),
        notes,
        args.day,
        out,
        args.trip,
        backend=args.ai,
        facts=facts,
        gazetteer=Path(args.gazetteer) if args.gazetteer else None,
        hints=hints,
        limit=args.candidates,
        reel_video_id=args.reel_video_id or "",
        reel_quote=quote,
        reel_quote_source=quote_source,
        reel_place=getattr(args, "reel_place", None) or "",
        reel_at=getattr(args, "reel_at", None),
        reel_photo_post_at=getattr(args, "reel_photo_post_at", None),
        reel_approved_in_chat=getattr(args, "reel_approved_in_chat", None),
        reel_platforms=getattr(args, "reel_platform", None),
        recording_date=args.recording_date or "",
        used=ledger,
        facts_file=str(facts_path or ""),
        research=not getattr(args, "no_research", False),
        llm=getattr(args, "llm_choice", None),
        **_build_options(args),
    )


def _report(build, site, args, out, result, ledger=None, route=None) -> int:
    if getattr(result, "draft_status", ""):
        print(result.draft_status)
    for w in result.warnings:
        print(f"warning: {w}")
    for e in result.errors:
        print(f"ERROR: {e}")
    page = out / build.REVIEW_PAGE
    if page.is_file():
        print(f"review: {page}")
    else:
        print("review: no review page was written for this run")
    _preview_reel(build, args, out, result)
    preview = out / build.PREVIEW_PAGE
    if preview.is_file():
        print(f"preview: {preview}")
    if result.errors:
        print("blocked: nothing was written for publishing")
        return 2
    print(f"ready: {result.picks}")
    if result.draft and result.draft.usage:
        print(f"ai: {result.draft.backend} {result.draft.usage}")
    if not args.apply:
        print(
            "dry run: nothing published. Next: run again with --apply (the day, its "
            "Facebook and Instagram photo drafts, and the reel with --reel-video)."
        )
        return 0
    try:
        secret = journal_secret()
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"ERROR: the journal signing key could not be read ({exc}); run journal-secret once")
        return 3
    import json

    caps = json.loads((out / "captions.json").read_text(encoding="utf-8"))
    client = site.JournalClient(args.origin, secret)
    # A draft by default: the day's one Approve on the phone makes it public, then the
    # photo post goes out. ``--public`` opts out; a site without drafts saves it public.
    want_draft = not getattr(args, "public", False)
    try:
        done = site.publish(
            client,
            args.trip,
            args.day,
            result.picks,
            replace=args.replace,
            alts=caps.get("alts") or {},
            place=caps.get("place") or {},
            draft=want_draft,
            expect_digest=getattr(args, "site_digest", None),
        )
    except site.JournalError as exc:
        print(f"ERROR: {exc}")
        return 3
    url = build.journal_url(args.trip, args.day)
    if done.get("draft"):
        print(
            f"website: day {args.day} saved as draft, not public yet: it goes public on the "
            f"day's Approve ({done['photos']} photos): {url}"
        )
    else:
        print(f"website: day {args.day} saved ({done['photos']} photos): {url}")
    handed = _hand_over_captions(caps, args, url)
    if want_draft and not done.get("draft"):
        if done.get("was_public"):
            print(
                f"note: day {args.day} was already public, so the site kept it public "
                "(an edit never takes a public day back off)"
            )
        elif not done.get("site_has_drafts"):
            print(
                f"WARNING: day {args.day} is PUBLIC now, not a draft: the site does not "
                "support draft days yet (its save answer has no draft field), so it showed the "
                "day at once; the day's Approve no longer gates the website"
            )
        else:
            print(
                f"WARNING: day {args.day} is PUBLIC now, not a draft: the site's read-back "
                "shows no draft flag on it, so the day's Approve no longer gates the website"
            )
    if ledger is not None:
        n = build.record_used(ledger, args.trip, args.day, result.picked)
        print(
            f"used-photo ledger: {n} photo(s) recorded as {build.journal_use(args.trip, args.day)}"
        )
    if done.get("draft"):
        print(
            "photo post: waits for the day's Approve on the phone; that one Approve makes the "
            "website day public, then the media bridge posts the photos to Facebook and Instagram"
        )
    else:
        print(
            "photo post: the media bridge drafts it for Facebook and Instagram from the "
            "saved day; approve both on the phone"
        )
    if route is not None:
        handed = _hand_over_route_reel(build, args, out, route, not done.get("draft")) or handed
    if args.reel_video or getattr(args, "reel_stills", None):
        reel = _hand_over_reel(build, args, out, day_public=not done.get("draft"))
        return reel or handed
    return handed


def _hand_over_route_reel(build, args, out, route, day_public: bool) -> int:
    """Leave the route reel in the local day-reels inbox as its own reel: the same
    digest, Approve and receipts as every other reel."""
    import json

    from ...journal_day import regions as rg
    from ...journal_day import route_reel as rr
    from ...publishing import day_reels
    from ..handlers.day_reels import local_inbox_dir

    caps = json.loads((out / "captions.json").read_text(encoding="utf-8"))
    run = json.loads((out / "run.json").read_text(encoding="utf-8"))
    draft = run.get("draft") or {}
    country, region = str(draft.get("country") or ""), str(draft.get("region") or "")
    try:
        request = day_reels.drop_local_request(
            local_inbox_dir(),
            route.output,
            reel_id=rr.reel_id(args.trip, args.day),
            caption=day_reels.reel_caption(caps["instagram"]["caption"]),
            recording_date=args.recording_date or route.argv[route.argv.index("--recorded-on") + 1],
            journal_url=build.journal_url(args.trip, args.day),
            title_card=args.reel_title,
            country=country,
            place=rg.label(country, region) if region else "",
            approved_in_chat=getattr(args, "reel_approved_in_chat", None),
            platforms=getattr(args, "reel_platform", None),
        )
    except (OSError, ValueError) as exc:
        print(f"ERROR: route reel not handed over: {exc}")
        return 4
    when = "now" if day_public else f"once day {args.day} is public (the day's Approve)"
    print(
        f"route reel: handed to day-reels ({request.name}); it goes out {when}, like the other reels"
    )
    return 0


def _hand_over_captions(caps: dict, args, url: str) -> int:
    """Leave the day's captions for the media bridge, which puts them on the day's
    Facebook and Instagram drafts before the one Approve (``journal-captions``)."""
    from ...journal_day import captions_inbox

    try:
        path = captions_inbox.drop(captions_inbox.inbox_dir(), caps, args.trip, args.day, url)
    except (OSError, ValueError) as exc:
        print(
            f"ERROR: captions not handed over: {exc}; the posts keep words built from the "
            "website entry until this day is saved again with --apply --replace"
        )
        return 5
    print(
        f"captions: handed to the media bridge ({path.name}); its Facebook and Instagram "
        "drafts carry exactly these words"
    )
    return 0


def cmd_journal_captions(args, config=None) -> int:
    """``journal-captions pending [--json]``: the saved days' captions waiting in the
    inbox for the media bridge. Read-only."""
    import json

    from ...journal_day import captions_inbox

    inbox = captions_inbox.inbox_dir()
    entries, skipped = captions_inbox.pending(inbox)
    if args.json:
        print(
            json.dumps(
                {"schema": captions_inbox.PENDING_SCHEMA, "days": entries, "skipped": skipped},
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 0
    if not entries and not skipped:
        print(f"no journal day captions in {inbox}")
    for e in entries:
        print(f"{e['trip']} day {e['day']}: {e['journal_url']}")
    for name in skipped:
        print(f"skipped {name}: not a journal day's captions")
    return 0


def _shown_quote(args) -> str:
    """What the reel burns for its quote: the words, then the attribution."""
    from ...publishing.reel_quote import shown_text

    return shown_text(*_reel_quote(args))


def _reel_only(build, args, out) -> int:
    """``--reel-only``: hand over just the day's photo reel, for the day the last
    ``--apply`` saved from this folder (its ``captions.json`` and ``run.json`` in the
    output folder). No model call, no website save, no captions. A reel already
    handed over for the day is left as it is (exit 0): a re-run never makes a second."""
    from ..handlers.day_reels import local_inbox_dir

    if not (args.apply and getattr(args, "reel_stills", None)) or args.reel_video:
        print("ERROR: --reel-only needs --apply and --reel-stills (a photo reel)")
        return 2
    if getattr(args, "route_reel", False):
        print(
            "ERROR: --reel-only hands over the photo reel alone and never makes the route "
            "film, so --route-reel cannot go with it; run the route film without --reel-only"
        )
        return 2
    if not (out / "captions.json").is_file():
        print(f"ERROR: --reel-only: no saved day in {out}; save it with --apply first")
        return 2
    request = local_inbox_dir() / f"{args.trip}-day{args.day}.json"
    if request.exists():
        print(f"reel: already handed over ({request.name}); nothing new")
        return 0
    opts = _build_options(args)
    result = build.plan_reel_only(
        Path(args.photos), out, opts["reel_stills"], keep_order=opts["reel_keep_order"],
        focus=opts["reel_focus"], seconds=opts["reel_seconds"],
        quote=_shown_quote(args), gpx_dir=opts["gpx_dir"],
        gpx_files=opts["gpx_files"], voice_notes=opts["voice_notes"], time_zone=opts["time_zone"],
    )  # fmt: skip
    for w in result.warnings:
        print(f"warning: {w}")
    for e in result.errors:
        print(f"ERROR: {e}")
    if result.errors:
        print("blocked: no reel handed over")
        return 2
    return _hand_over_reel(build, args, out, day_public=False)


def _reel_common(build, args, out: Path) -> dict:
    """The day reel's request fields (caption, title, place, quote, ...), from the saved
    run. Raises ``ValueError`` for a quote or caption the reel cannot carry. The
    hand-over and the preview render both read it, so they cannot differ."""
    from ...publishing import day_reels

    quote, quote_source = _reel_quote(args)
    caps = json.loads((out / "captions.json").read_text(encoding="utf-8"))
    run_path = out / "run.json"
    run = json.loads(run_path.read_text(encoding="utf-8")) if run_path.exists() else {}
    when = args.recording_date or ""
    if not when:
        dates = sorted(p["taken"] for p in run.get("photos", []) if p.get("taken"))
        when = dates[0][:10] if dates else ""
    # The title card's flag follows the journey's country (none when unknown).
    country = str((run.get("draft") or {}).get("country") or "")
    place = getattr(args, "reel_place", None) or ""
    if not place and not args.reel_video:
        # A photo reel's floor: the day's county (the journey's base county when the
        # notes name no place and no photo has GPS). day-reels shows a county or broader
        # area with no GPS check, and checks a town against the stills' own GPS.
        from ...journal_day import regions as rg

        region = str((run.get("draft") or {}).get("region") or "")
        place = rg.label(country, region) if region else ""
    return dict(
        reel_id=f"{args.trip}-day{args.day}",
        caption=day_reels.reel_caption(caps["instagram"]["caption"]),
        recording_date=when,
        journal_url=build.journal_url(args.trip, args.day),
        title_card=args.reel_title,
        country=country,
        quote=quote,
        quote_source=quote_source,
        sights=getattr(args, "reel_sights", None) or "",
        shots=_reel_shots(args) or None,
        quote_shot=getattr(args, "reel_quote_shot", None) or "",
        place=place,
        at=getattr(args, "reel_at", None),
        photo_post_at=getattr(args, "reel_photo_post_at", None),
        approved_in_chat=getattr(args, "reel_approved_in_chat", None),
        platforms=getattr(args, "reel_platform", None),
    )


def _local_reel_request(common: dict):
    """The ``DayReelRequest`` the hand-over would drop for ``common``."""
    from ...publishing import day_reels

    doc = day_reels._local_request_doc(**common)
    return day_reels.parse_request(f"{common['reel_id']}.json", json.dumps(doc))


def _reel_inputs_digest(args, common: dict) -> str:
    """The digest of what the finished reel is rendered from (title, place, flag, quote,
    source bytes): what the preview rendered and the queue will render."""
    from ...publishing import day_reels

    request = _local_reel_request(common)
    inputs = day_reels.reel_render_inputs(
        request,
        common["journal_url"],
        day_reels._file_sha256(Path(args.reel_video)),
        request.country,
    )
    return day_reels.reel_render_inputs_sha256(inputs)


def _preview_reel(build, args, out, result) -> None:
    """Show the day's reel in ``preview.html`` as the FINISHED render (the stabilise,
    grade and title card the queue would burn), or say it is not approvable."""
    from ...journal_day import reel_preview as rp

    video = getattr(args, "reel_video", None)
    if not (video or getattr(args, "reel_video_id", None)) or result.errors or not result.draft:
        return
    if not video:
        rp.apply(out, None, why="the reel is a Drive file (--reel-video-id): not rendered here")
        print("reel preview: NOT the finished version, not approvable (Drive file, not rendered)")
        return
    try:
        common = _reel_common(build, args, out)
        record = rp.render(out, Path(video), _local_reel_request(common), common["journal_url"])
    except (ValueError, OSError) as exc:
        rp.apply(out, None, why=str(exc))
        print(f"reel preview: NOT the finished version, not approvable: {exc}")
        return
    rp.apply(out, record)
    if record["status"] == "finished":
        print(f"reel preview: finished render {out / record['file']}")
    else:
        print(f"reel preview: NOT the finished version, not approvable: {record['reason']}")


def _hand_over_reel(build, args, out, day_public: bool = True) -> int:
    """Leave the day's reel in the local inbox: the next ``day-reels --apply``
    blurs it, adds the site and title card, and queues it for Facebook,
    Instagram and YouTube with the day link as the first comment. day-reels holds
    a reel whose day is not public on the site yet (a draft waiting for its
    Approve), so the link never goes out before the page it points at."""
    from ...publishing import day_reels
    from ..handlers.day_reels import local_inbox_dir, local_state_dir

    try:
        common = _reel_common(build, args, out)
    except ValueError as exc:
        print(f"ERROR: reel not handed over: {exc}")
        return 4
    from ...journal_day import used_media as um

    use = f"{um.REEL_PREFIX}{args.trip}/day-{args.day}"
    place = common["place"]
    from ...publishing import reel_sights

    sights_problems = reel_sights.sights_place_problems(common["sights"], place=place)
    if sights_problems:  # refused here, before the Approve, not at render time
        for problem in sights_problems:
            print(f"ERROR: reel not handed over: {problem}")
        return 4
    if not args.reel_video:
        # A photo reel: its plan and the developed stills it renders from, both
        # written before the Approve. day-reels renders that plan and nothing else.
        try:
            request = day_reels.drop_local_photo_reel(
                local_inbox_dir(), out / build.REEL_PLAN_NAME, out / build.REEL_STILLS_DIR,
                state_dir=local_state_dir(), **common,
            )  # fmt: skip
        except (OSError, ValueError) as exc:
            print(f"ERROR: reel not handed over: {exc}")
            return 4
        print(f"reel: plan {build.REEL_PLAN_NAME} fixed before the Approve; day-reels renders it")
    else:
        from ...journal_day import reel_preview as rp

        try:  # the owner approves what posts: only the finished render, as previewed
            common["preview_inputs_sha256"] = rp.require_finished(
                out, _reel_inputs_digest(args, common)
            )
        except (OSError, ValueError) as exc:
            print(f"ERROR: reel not handed over: {exc}")
            return 4
        ledger = None if getattr(args, "no_used_ledger", False) else um.UsedMedia(args.used_ledger)
        try:
            hashes = um.video_frame_hashes(Path(args.reel_video)) if ledger else []
            earlier = um.reused_reel(ledger, hashes, use) if ledger else ""
            if earlier:
                print(f"ERROR: reel not handed over: its clips already went out in {earlier}")
                return 4
            request = day_reels.drop_local_request(
                local_inbox_dir(), Path(args.reel_video), **common
            )
            for h in hashes:
                ledger.record(h, use, Path(args.reel_video).name)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            print(f"ERROR: reel not handed over: {exc}")
            return 4
        finally:
            if ledger is not None:
                ledger.close()
    if getattr(args, "reel_approved_in_chat", None):
        print(f"reel: approved in chat, recorded when it is queued: {args.reel_approved_in_chat}")
    if day_public:
        named = ", ".join(
            p.capitalize() for p in (getattr(args, "reel_platform", None) or day_reels.PLATFORMS)
        )
        print(f"reel: handed to day-reels ({request.name}); it goes to {named}")
    else:
        print(
            f"reel: handed to day-reels ({request.name}); it holds until day {args.day} is "
            "public on the site (the day's Approve), then goes to Facebook, Instagram and "
            "YouTube with the day link"
        )
    return 0


def cmd_used_media(args, config=None) -> int:
    """``gomoveshift used-media add|check|forget|list``: the used-photo ledger."""
    from ...journal_day import photos as ph
    from ...journal_day import used_media as um

    if args.action in ("add", "check") and not args.folder:
        print(f"ERROR: used-media {args.action} needs a photos folder")
        return 2
    if args.action in ("add", "forget") and not args.use.strip():
        print(f"ERROR: used-media {args.action} needs --use (where the photos went)")
        return 2
    with um.UsedMedia(args.ledger) as ledger:
        if args.action == "add":
            added, notes = ledger.record_folder(
                args.folder, args.use, getattr(args, "originals", None)
            )
            for note in notes:
                print(f"warning: {note}")
            print(f"recorded {added} photo(s) as {args.use} in {ledger.path}")
            return 0
        if args.action == "forget":
            print(f"removed {ledger.forget(args.use)} row(s) for {args.use}")
            return 0
        if args.action == "list":
            for u in ledger.uses():
                print(f"{u.recorded_at}\t{u.use}\t{u.source}")
            return 0
        used = unused = 0
        for path in ph.list_photos(args.folder):
            photo = ph.measure(path)
            hit = ledger.match(photo.phash, photo.taken)
            if hit:
                used += 1
                print(f"used\t{path.name}\t{hit.use}")
            else:
                unused += 1
                print(f"unused\t{path.name}")
        print(f"{unused} unused, {used} already used")
        return 0
