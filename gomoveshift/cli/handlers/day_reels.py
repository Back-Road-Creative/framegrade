"""``gomoveshift day-reels [--apply]`` and ``day-reels authorize --folder-id <id>``.

``authorize`` is the one-time read-only Drive sign-in; the token is SOPS-encrypted and
never printed. See ``docs/social-publishing-queue.md`` ("Day reels from Drive").
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from ...paths import gms_data_home
from ...publishing.day_reels import (
    DriveReadError,
    LocalInbox,
    Outcome,
    RcloneDrive,
    parse_authorize_output,
    process_requests,
)

__all__ = [
    "ClientUnavailableError",
    "Outcome",
    "cmd_day_reels",
    "credentials_path",
    "local_inbox_dir",
    "local_state_dir",
]

_FOLDER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{9,127}")


def local_inbox_dir() -> Path:
    """Where ``journal-day --apply --reel-video`` leaves a reel for this command."""
    return gms_data_home() / "day_reels" / "inbox"


def local_state_dir() -> Path:
    """Where ``day-reels`` keeps its ledger and work folders (``state_dir``)."""
    return gms_data_home() / "day_reels"


def credentials_path() -> Path:
    """``GMS_DAY_REELS_DRIVE_ENC``, else ``day_reels_drive.json.enc`` beside
    the pipeline's Drive token (same directory, same keyring)."""
    raw = os.environ.get("GMS_DAY_REELS_DRIVE_ENC", "").strip()
    if raw:
        return Path(raw).expanduser()
    from ...pipeline import uploader

    return Path(uploader.DEFAULT_TOKEN_ENC).parent / "day_reels_drive.json.enc"


def _decrypt(path: Path) -> dict:
    from ...pipeline.uploader import sops_decrypt_json

    return sops_decrypt_json(path)


def _encrypt(data: dict, path: Path) -> None:
    from ...pipeline import uploader
    from ...pipeline._yt_creds import sops_age_recipients

    recipients = sops_age_recipients(Path(uploader.DEFAULT_TOKEN_ENC)) or None
    uploader.sops_encrypt_json(data, path, age_recipients=recipients)


class ClientUnavailableError(RuntimeError):
    """The pipeline's own Google OAuth client could not be read."""


def _pipeline_client() -> tuple:
    """``(client_id, client_secret)`` of the pipeline's own Google client, read from its Drive
    token (``GMS_DRIVE_TOKEN_ENC``). Signing in through it keeps day reels off rclone's
    built-in client, whose quota every rclone user shares."""
    from ...pipeline import uploader

    try:
        data = _decrypt(Path(uploader.DEFAULT_TOKEN_ENC))
    except Exception as exc:  # unreadable for any reason: refuse, never fall back
        raise ClientUnavailableError(
            f"pipeline Drive token unreadable ({type(exc).__name__})"
        ) from None
    client = (str(data.get("client_id") or ""), str(data.get("client_secret") or ""))
    if not all(client):
        raise ClientUnavailableError("pipeline Drive token has no client_id/client_secret")
    return client


def _authorize(args) -> int:
    folder_id = args.folder_id or ""
    if not _FOLDER_ID.fullmatch(folder_id):
        print("Error: --folder-id must be the Drive folder id of the day-reels request folder.")
        return 2
    # rclone decodes the blob as URL-safe, unpadded base64 (padding is "illegal").
    blob = json.dumps({"scope": "drive.readonly"}).encode()
    scope = base64.urlsafe_b64encode(blob).decode().rstrip("=")
    try:
        client_id, client_secret = _pipeline_client()
    except ClientUnavailableError as exc:
        print(
            f"Error: cannot sign in through the pipeline's own Google client: {exc}; nothing was saved."
        )
        return 1
    # The client travels in the child's environment, never argv (rclone reads RCLONE_DRIVE_*).
    env = dict(
        os.environ, RCLONE_DRIVE_CLIENT_ID=client_id, RCLONE_DRIVE_CLIENT_SECRET=client_secret
    )
    print("Open the link rclone prints below, choose the Google account, and tap Allow.")
    result = subprocess.run(
        ["rclone", "authorize", "drive", scope, "--auth-no-open-browser"],
        stdout=subprocess.PIPE,
        text=True,
        check=False,
        env=env,
    )
    if result.returncode != 0:
        print(f"Error: rclone authorize exited {result.returncode}; nothing was saved.")
        return 1
    try:
        token = parse_authorize_output(result.stdout)
    except ValueError as exc:
        print(f"Error: {exc}; nothing was saved.")
        return 1
    path = credentials_path()
    # The token only refreshes through the client that issued it, so the pair is stored together.
    _encrypt(
        {
            "rclone_token": token,
            "folder_id": folder_id,
            "client_id": client_id,
            "client_secret": client_secret,
        },
        path,
    )
    print(f"Saved the read-only Drive sign-in (encrypted) to {path}")
    return 0


def _free_clips(project: str) -> None:
    """Forget a discarded local reel's clip frames in the used-media ledger: it
    never went out, so another day's reel may use those clips."""
    from ...journal_day import used_media as um

    use = um.reel_use(project)
    if not use:
        return
    with um.UsedMedia() as ledger:
        print(f"DAY_REEL freed {ledger.forget(use)} clip frame(s) of {use}")


def _queue_action(args, config, now: str) -> int:
    """``pending``, ``discard`` and ``already-posted``: the reel's own queue rows."""
    from ...publishing import day_reel_gate
    from ...publishing.queue import open_queue_db

    conn = open_queue_db(Path(config.seo.storage_path))
    try:
        if args.action == "pending":
            from ...publishing import queue_time

            queue_time.ensure_schema(conn)
            reels = day_reel_gate.pending(conn, now=now)
            # Additive to v1: slot_at / slot_waits_for_photo_post / hold_reason /
            # slot_missed / approval_source per reel, the day reels' live alerts (every
            # kind), newest first, and push: whether any alert reaches the phone.
            alerts = [
                {k: a[k] for k in ("kind", "project", "day_link", "slot_at", "reason", "at")}
                for a in queue_time.alerts(conn, now=now, prefix=day_reel_gate.PROJECT_PREFIX)
            ]
            from .queue_time import push_state

            push = push_state()
            if getattr(args, "json", False):
                print(
                    json.dumps(
                        {
                            "schema": "gms.day_reels_pending/v1",
                            "reels": reels,
                            "alerts": alerts,
                            "push": push,
                        }
                    )
                )
                return 0
            if push["problem"]:
                print(f"DAY_REEL_ALERTS_NOT_PUSHED {push['problem']}")
            for alert in alerts:
                print(f"DAY_REEL_ALERT {alert['kind']} {alert['project']}: {alert['reason']}")
            if not reels:
                print("DAY_REELS nothing waiting")
            for reel in reels:
                platforms = ",".join(f"{k}={v}" for k, v in sorted(reel["platforms"].items()))
                hold = f"; held: {reel['hold_reason']}" if reel.get("hold_reason") else ""
                source = reel.get("approval_source")
                approved = f" (approved: {source})" if source else ""
                print(f"DAY_REEL {reel['state']}{approved} {reel['project']}: {platforms}{hold}")
            return 0
        project = getattr(args, "project", None) or ""
        if args.action == "edit-words":
            return _edit_words(conn, args, project, now)
        try:
            if args.action == "discard":
                evidence = getattr(args, "evidence", None) or "day-reels discard on the box"
                gone = day_reel_gate.discard(conn, project, evidence=evidence, now=now)
                print(f"DAY_REEL discarded {project}: cancelled {gone}")
                _free_clips(project)
            elif args.action == "record-approval" and getattr(args, "from_day_approval", False):
                results = day_reel_gate.approve_from_day(
                    conn, evidence=getattr(args, "evidence", None) or "",
                    shown=list(getattr(args, "sha256", None) or []), now=now,
                )  # fmt: skip
                if getattr(args, "json", False):
                    print(json.dumps({"schema": "gms.day_reels_day_approval/v1", "reels": results}))
                for r in results if not getattr(args, "json", False) else []:
                    print(f"DAY_REEL {r['outcome']} {r['project']}: {r['detail']}")
                if not results and not getattr(args, "json", False):
                    print("DAY_REELS no reel of that day is waiting")
                return 2 if any(r["outcome"] in ("not_shown", "refused") for r in results) else 0
            elif args.action == "record-approval":
                from ...publishing.day_reel_schedule import late_slot_finder

                shas = getattr(args, "sha256", None) or []
                if len(shas) > 1:
                    raise ValueError("record-approval approves one render: give one --sha256")

                evidence = day_reel_gate.approval_evidence(getattr(args, "evidence", None) or "")
                try:
                    moved = day_reel_gate.approve(
                        conn, project, media_sha256=shas[0] if shas else "",
                        evidence=evidence, now=now, slot_for=late_slot_finder(),
                    )  # fmt: skip
                except ValueError:
                    raise
                except Exception as exc:  # noqa: BLE001 -- approval kept; dispatch moves it
                    print(
                        f"DAY_REEL approved {project} ({day_reel_gate.approval_source(evidence)}: "
                        f"{evidence}), after its slot; its new slot can't be set "
                        f"yet ({exc}), so it holds until dispatch can move it"
                    )
                    return 0
                when = f", moved to {moved[1]} (approved after its slot)" if moved else ""
                source = day_reel_gate.approval_source(evidence)
                print(
                    f"DAY_REEL approved {project} ({source}: {evidence}): posts to Facebook, "
                    f"Instagram and YouTube in its slot{when}"
                )
            else:
                day_reel_gate.mark_already_live(
                    conn, project, args.platform or "", args.url or "",
                    source="day-reels already-posted", now=now,
                )  # fmt: skip
                print(f"DAY_REEL already-posted {project} on {args.platform}: {args.url}")
        except ValueError as exc:
            print(f"Error: {exc}")
            return 2
        return 0
    finally:
        conn.close()


def _push_request_alerts(state_dir: Path, outcomes, now: str) -> int:
    """A refused reel, one held past the grace, or a source that could not be read reaches the
    phone (never fails the run). Returns how many alerts could not be pushed: with no push
    address that is an error the run says out loud, and the alerts stay due for the next."""
    from ...console import notify
    from ...publishing import day_reel_request_alerts as alerts

    try:
        moment = datetime.fromisoformat(now)
        alerts.note_ledger(state_dir, now)  # refusals written before a run died
        alerts.note(state_dir, outcomes, now)
        sent = alerts.push_due(state_dir, moment, alerts.notify_sender())
        if sent:
            print(f"DAY_REELS pushed {sent} alert(s) about reels not queued")
        unsent = len(alerts.due(state_dir, moment))
        if unsent:
            why = notify.destination_problem() or "the push did not go out; retried next run"
            print(f"DAY_REELS {unsent} alert(s) not pushed: {why}")
        return unsent
    except Exception as exc:  # noqa: BLE001 -- an alert never fails the run
        print(f"DAY_REELS alert push failed: {type(exc).__name__}: {exc}")
        return 0


def _load_shots(path):
    """The shots of ``--shots`` (a JSON list of ``{label, start, end}``); None without it."""
    from ...publishing import reel_sights
    from ...publishing.day_reels import StandaloneRenderError

    if not path:
        return None
    try:
        return reel_sights.parse_shots(json.loads(Path(path).read_text()), name="--shots")
    except (OSError, ValueError) as exc:  # json.JSONDecodeError is a ValueError
        raise StandaloneRenderError(f"--shots {path} could not be used: {exc}") from exc


def _render_clip(args) -> int:
    """``day-reels render-clip``: a standalone phone reel for the owner to watch."""
    from ...publishing import refusals
    from ...publishing.asset_plan import REEL_PLATFORMS
    from ...publishing.day_reels import (
        StandaloneRenderError,
        render_standalone_clip,
        standalone_preflight,
    )

    check = bool(getattr(args, "check", False))
    if args.source is None or (args.out is None and not check):
        print("Error: render-clip needs --source <clip> and --out <folder>")
        return 2
    platforms = tuple(getattr(args, "reel_platform", None) or REEL_PLATFORMS)
    if check:  # the same list the render runs first; nothing rendered, nothing written
        try:
            shots = _load_shots(getattr(args, "shots", None))
        except StandaloneRenderError as exc:
            print(f"RENDER_CLIP faults (1): {exc}")
            return refusals.EXIT_FAULTS
        found = standalone_preflight(
            args.source,
            args.out,
            place=args.place or "",
            title=getattr(args, "title", None) or "",
            country=getattr(args, "country", None) or None,
            quote=getattr(args, "quote", None) or "",
            quote_source=getattr(args, "quote_source", None) or "",
            quote_shot=getattr(args, "quote_shot", None) or "",
            shots=shots,
            platforms=platforms,
        )
        if found.ready:
            print("RENDER_CLIP ready")
            return refusals.EXIT_READY
        print(f"RENDER_CLIP faults ({len(found.faults)}):")
        for line in refusals.lines(found.faults):
            print(f"  {line}")
        return refusals.EXIT_FAULTS
    try:
        shots = _load_shots(getattr(args, "shots", None))
        receipt = render_standalone_clip(
            args.source,
            args.out,
            place=args.place or "",
            title=getattr(args, "title", None) or "",
            country=getattr(args, "country", None) or None,
            quote=getattr(args, "quote", None) or "",
            as_shot=bool(getattr(args, "as_shot", False)),
            quote_source=getattr(args, "quote_source", None) or "",
            quote_shot=getattr(args, "quote_shot", None) or "",
            shots=shots,
            platforms=platforms,
        )
    except StandaloneRenderError as exc:
        print(f"RENDER_CLIP refused: {exc}")
        return 1
    out = Path(args.out)
    print(f"RENDER_CLIP ok: {out / 'short_01.mp4'} sha256={receipt['output_sha256']}")
    print(f"RENDER_CLIP receipt: {out / 'short_01.receipt.json'}")
    print(f"RENDER_CLIP place shown: {receipt['place_shown'] or '(none)'}")
    print(f"RENDER_CLIP title card: {receipt['title_card'] or '(none)'}")
    print(f"RENDER_CLIP quote: {receipt['quote'] or '(none)'}")
    if receipt.get("quote_window"):
        start, end = receipt["quote_window"]
        print(f"RENDER_CLIP quote window: {start:g}-{end:g} s")
    if receipt.get("quote_verification"):
        print(f"RENDER_CLIP quote source: {receipt['quote_verification']['url']} (verified)")
    for note in receipt["notes"]:
        print(f"RENDER_CLIP note: {note}")
    return 0


def _edit_words(conn, args, project: str, now: str) -> int:
    """``edit-words``: JSON on stdout always. Exit 0 written (or nothing to change), 2 refused
    (``{"ok": false, "refused": <code>, "reason": ...}``, nothing written)."""
    from ...publishing import day_reel_words

    try:
        shas = getattr(args, "sha256", None) or []
        if len(shas) != 1 or not getattr(args, "words_digest", None):
            raise day_reel_words.WordsRefusedError(
                "invalid", "edit-words needs one --sha256, --words-digest and --words-file"
            )
        try:
            words = json.loads(Path(args.words_file).read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError) as exc:
            raise day_reel_words.WordsRefusedError(
                "invalid", f"the words file is unreadable: {exc}"
            )
        result = day_reel_words.edit_words(
            conn, project, media_sha256=shas[0], shown_digest=args.words_digest,
            words=words, now=now,
        )  # fmt: skip
        code = 0
    except day_reel_words.WordsRefusedError as exc:
        result = {
            "schema": day_reel_words.SCHEMA, "ok": False, "project": project,
            "refused": exc.code, "reason": exc.reason,
        }  # fmt: skip
        code = 2
    print(json.dumps(result))
    return code


def cmd_day_reels(args, config) -> int:
    if args.action == "authorize":
        return _authorize(args)
    if args.action == "render-clip":
        return _render_clip(args)
    if args.action in ("pending", "discard", "already-posted", "record-approval", "edit-words"):
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        return _queue_action(args, config, now)

    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    state_dir = gms_data_home() / "day_reels"
    storage = Path(config.seo.storage_path)
    outcomes, rc = [], 0
    # The photo post's time from Meta when the spool has no row (a browser-posted photo
    # post); the credentials are read only when a reel asks.
    from ...publishing.day_reel_live import build_photo_post_lookup

    meta_photo_post = build_photo_post_lookup(lambda: Path(config.seo.credentials_dir))

    configured = getattr(getattr(config, "photos", None), "gpx_dir", "") or ""
    gpx_dir = Path(configured) if configured else None  # a GPS-less phone clip is placed by it
    named = str(getattr(getattr(config, "photos", None), "gazetteer", "") or "").strip()
    # The GeoNames file the place labels use: a quote naming a place is burned only when
    # the place is in the clip's county, and refused when there is no file to check it by.
    gazetteer = Path(named) if named else None

    def run(source) -> None:
        outcomes.extend(
            process_requests(
                source,
                state_dir=state_dir,
                storage_path=storage,
                apply=bool(args.apply),
                now_utc=now,
                meta_photo_post=meta_photo_post,
                gpx_dir=gpx_dir,
                gazetteer=gazetteer,
            )
        )

    from ...console import notify
    from ...publishing import day_reel_request_alerts as alerts

    def read(source, name: str) -> None:
        """Process one source; a read failure is alerted (and cleared once it reads again)."""
        nonlocal rc
        try:
            run(source)
        except DriveReadError as exc:
            print(f"DAY_REELS {name} failed: {exc}")
            rc = 1
            if args.apply:
                alerts.note_failure(state_dir, name, str(exc), now)
        else:
            if args.apply:
                alerts.clear_failure(state_dir, name)

    try:
        # Reels left on this machine first: they need no Drive sign-in.
        read(LocalInbox(local_inbox_dir()), "local inbox")
        path = credentials_path()
        if not path.exists():
            print(
                f"DAY_REELS Drive skipped: no Drive sign-in at {path} "
                "(run: gomoveshift day-reels authorize)"
            )
        else:
            creds = _decrypt(path)
            drive = RcloneDrive(
                folder_id=creds["folder_id"],
                token=creds["rclone_token"],
                client_id=creds.get("client_id", ""),
                client_secret=creds.get("client_secret", ""),
            )
            read(drive, "drive")
    except Exception as exc:  # anything else: the refusals already written still reach the phone
        if args.apply:
            alerts.note_failure(state_dir, "day-reels run", f"{type(exc).__name__}: {exc}", now)
            _push_request_alerts(state_dir, outcomes, now)
        raise
    if args.apply:
        alerts.clear_failure(state_dir, "day-reels run")
        unsent = _push_request_alerts(state_dir, outcomes, now)
        if unsent and notify.destination_problem():
            rc = rc or 1  # no push address: an error every run until one is set
    if not outcomes and rc == 0:
        print("DAY_REELS no requests")
    for outcome in outcomes:
        ids = ",".join(str(i) for i in outcome.delivery_ids)
        suffix = f" ids={ids}" if ids else ""
        print(f"DAY_REEL {outcome.state} {outcome.name}: {outcome.reason}{suffix}")
    return rc
