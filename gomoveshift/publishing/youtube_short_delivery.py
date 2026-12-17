"""Explicitly injected YouTube Shorts delivery: the media bridge's reel, as a Short.

Owner, 2026-12-05: every reel goes to Facebook, Instagram and YouTube Shorts,
enforced in code. The media bridge posts a Picker video to Facebook
(``facebook_reel_delivery``) and Instagram (``instagram_reel_delivery``); this
consumer uploads the same approved reel to the channel as a Short, through the
existing uploader (``YouTubeUploader.upload_video``: its resumable
``videos.insert``, API-limit checks, publication gate and operator hold). Its
text and privacy are the day reels' own (``day_reels``): the title from the
caption's first line (:func:`day_reels.youtube_title`), the caption as the
description with ``#Shorts`` (:func:`day_reels.youtube_short_description`: a
Picker reel has no journal day to link), the caption's hashtags as tags, the
bio line dropped (:func:`day_reels.without_bio`), category 2 as every queued
Short, and :func:`youtube_adapter.upload_schedule` for privacy (a slot already
come goes up public; a later one private with ``publishAt``).

It keeps the bridge's rules, as ``instagram_reel_delivery`` does:

- nothing is written without a fresh trusted authorization for this exact reel
  (``authorize``), re-read right before the one public write;
- the file must be a Short (vertical or square, at most
  :data:`day_reels.MAX_SHORT_SECONDS`), checked before anything is sent; one
  that is not is settled ``not_sent``, never cut or sent as a long video;
- the token's channel must be the approved channel (``channels.list mine``);
- before a first upload, the channel's newest uploads are read: one already
  carrying this exact title settles the attempt ``already_live`` and nothing is
  sent (posted once);
- the one public write, ``videos.insert``, is checkpointed before it is sent
  and never replayed. An insert with no answer is looked for among the
  channel's newest uploads (same title, uploaded after the checkpoint, held by
  no other attempt); exactly one match is adopted, none or several hold it,
  and past :data:`RECONCILE_WINDOW` it is settled ``unconfirmed``
  (``YouTubeShortNotPostedError``), never sent again. An insert the uploader
  refused before sending (spent quota, the publication gate) is settled
  ``not_sent``; the operator's hold puts the attempt back where it was;
- each settled outcome is recorded once in ``youtube_short_attempts``: the
  binding (proof) with its sha256, and on success the receipt.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import tempfile
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, NoReturn, Optional

from ..config import get_config
from ..operator_hold import PublishHeldError, refuse_if_held
from ..pipeline.drive_phases.youtube_uploader import (
    _enforce_youtube_api_limits,
    youtube_auth_refused,
)
from ..pipeline.exceptions import YouTubeQuotaError
from ..pipeline.final_text_record import PublicationGateError
from . import day_reels
from .media_fingerprint import fingerprint_media
from .youtube_adapter import upload_schedule
from .youtube_uploads_listing import list_uploads

log = logging.getLogger(__name__)

#: Ledger states. ``start_unknown``: no insert was ever sent, so a fresh
#: authorization may carry on. ``upload_unknown``: ``videos.insert`` may have
#: been sent, so only reads follow. The rest are settled.
START, UPLOAD_UNKNOWN, PUBLISHED = "start_unknown", "upload_unknown", "published"
NOT_SENT, ALREADY_LIVE, UNCONFIRMED = "not_sent", "already_live", "unconfirmed"
SETTLED = (NOT_SENT, ALREADY_LIVE, UNCONFIRMED)
#: How long an insert with no answer is looked for before it is settled
#: ``unconfirmed`` (one alert, never a second insert).
RECONCILE_WINDOW = timedelta(hours=2)
#: How long before the checkpoint a found upload may be timestamped (clock
#: skew), as ``youtube_adapter``'s lost-response adoption allows.
FIND_SKEW = timedelta(minutes=5)
#: The newest uploads read for the duplicate check and a lost insert.
RECENT_UPLOADS = 25
#: Every queued Short's category (``youtube_adapter``: ``payload.category or "2"``;
#: a day reel's payload category is empty).
CATEGORY = "2"
MAX_VIDEO_BYTES = 512 * 1024 * 1024
_HEX = r"[0-9a-f]{64}"
_VIDEO_ID = r"[A-Za-z0-9_-]{11}"
_CHANNEL = r"UC[A-Za-z0-9_-]{22}"
_DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"


class YouTubeShortAuthorizationError(Exception):
    """No new provider operation has been authorized."""


class YouTubeShortPendingError(Exception):
    """Not posted yet, or not confirmed: a started insert is never repeated."""


class YouTubeShortAuthBlockedError(YouTubeShortPendingError):
    """Still held, and YouTube refused the token: the caller pauses YouTube."""

    queue_state = "auth_blocked"


class YouTubeShortHeldError(YouTubeShortPendingError):
    """The operator's hold: nothing was sent, and the attempt may carry on later."""


class YouTubeShortNotPostedError(Exception):
    """Settled with no confirmed Short (``state``: not_sent, already_live or
    unconfirmed). Never asked again: the caller says it once."""

    def __init__(self, state: str, reason: str):
        super().__init__(f"YouTube Short {state}: {reason}")
        self.state, self.reason = state, reason


@dataclass(frozen=True, slots=True)
class AuthorizedYouTubeShort:
    """Trusted verifier output for one approved reel on one YouTube channel.

    ``scheduled_at`` is the reel's approved slot (its privacy, as day reels:
    :func:`youtube_adapter.upload_schedule`); ``recording_date`` the filmed-on
    day (``YYYY-MM-DD``) or ``None``, sent as ``recordingDetails`` as day reels do."""

    delivery_id: int
    queue_plan_hash: str
    plan_sha256: str
    receipt_sha256: str
    nonce: str
    item_index: int
    channel_id: str
    caption: str
    media_sha256: str
    video_bytes: bytes
    recording_date: Optional[str]
    scheduled_at: datetime
    not_before: datetime
    not_after: datetime
    valid_until: datetime
    kind: str
    audience: str
    media_purpose: str


@dataclass(frozen=True, slots=True)
class YouTubeShortReceipt:
    channel_id: str
    video_id: str
    plan_sha256: str
    receipt_sha256: str
    nonce: str
    item_index: int
    media_sha256: str
    privacy: str
    publish_at: str
    evidence: str
    url: str


def init_youtube_short_ledger(conn) -> None:
    """Explicit additive initialization; preserve any caller transaction."""
    conn.execute("SAVEPOINT youtube_short_schema")
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS youtube_short_attempts (
            delivery_id INTEGER PRIMARY KEY, plan_sha256 TEXT NOT NULL,
            item_index INTEGER NOT NULL, channel_id TEXT NOT NULL,
            binding TEXT NOT NULL, binding_sha256 TEXT NOT NULL, state TEXT NOT NULL,
            upload_started_at TEXT, title TEXT, privacy TEXT, publish_at TEXT, video_id TEXT,
            receipt TEXT, reason TEXT, UNIQUE(plan_sha256, item_index)
        )""")
    except BaseException:
        conn.execute("ROLLBACK TO youtube_short_schema")
        conn.execute("RELEASE youtube_short_schema")
        raise
    conn.execute("RELEASE youtube_short_schema")


def youtube_short_attempt(conn, delivery_id: int) -> dict | None:
    """The ledger row of one delivery, as stored (``binding``/``receipt`` JSON text)."""
    cursor = conn.execute(
        "SELECT * FROM youtube_short_attempts WHERE delivery_id=?", (delivery_id,)
    )
    value = cursor.fetchone()
    if value is None:
        return None
    return dict(zip((f[0] for f in cursor.description), tuple(value), strict=True))


@dataclass(frozen=True, slots=True)
class ShortText:
    title: str
    description: str
    tags: tuple


def short_text(caption: str, recording_date: Optional[str]) -> ShortText:
    """A Picker reel's Short text, by the day reels' rules (module docstring).
    Raises ``ValueError`` when the caption gives no title and no filmed-on day
    is known, when the title or the caption's first line names only a place
    (``reel_title.post_problem``), or when the text breaks a ``videos.insert`` limit."""
    from ..reel_title import post_problem

    plain = day_reels.without_bio(caption)
    title = day_reels.youtube_title(plain, recording_date or "")
    # A title or description lead that is only a place is never sent (owner, 2026-12-06).
    problem = post_problem(title=title, captions=[("YouTube description", plain)])
    if problem:
        raise ValueError(problem)
    text = ShortText(
        title=title,
        description=day_reels.youtube_short_description(plain),
        tags=day_reels.youtube_tags(plain),
    )
    _enforce_youtube_api_limits(text.title, text.description, list(text.tags))
    return text


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _day(value):
    if value is None:
        return True
    try:
        return _matches(_DATE, value) and bool(date.fromisoformat(value))
    except ValueError:
        return False


def _binding(proof: AuthorizedYouTubeShort) -> str:
    fields = (
        "delivery_id queue_plan_hash plan_sha256 receipt_sha256 nonce item_index "
        "channel_id caption media_sha256 recording_date kind audience media_purpose"
    ).split()
    value = {field: getattr(proof, field) for field in fields}
    for field in ("scheduled_at", "not_before", "not_after"):
        value[field] = getattr(proof, field).astimezone(timezone.utc).isoformat()
    return _json(value)


def _instant(value) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.utcoffset() is not None else parsed.replace(tzinfo=timezone.utc)


class YouTubeShortDelivery:
    """A durable consumer for one approved reel, with a dedicated local ledger.

    The caller binds ``delivery_id`` (a queue row on ``youtube``) to its
    approval in ``authorize`` and supplies the channel's ``YouTubeUploader``
    (``client``). ``probe`` reads the file's width, height and duration
    (default ``media_fingerprint.fingerprint_media``) before anything is sent."""

    def __init__(
        self,
        conn,
        client: Any,
        *,
        authorize: Callable[[int], AuthorizedYouTubeShort] | None = None,
        clock: Callable[[], datetime] | None = None,
        probe: Callable[[Path], Any] | None = None,
    ):
        self._conn, self._client, self._authorize = conn, client, authorize
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._probe = probe or fingerprint_media
        init_youtube_short_ledger(conn)
        conn.commit()

    # -- authority -------------------------------------------------------------

    def _now(self):
        value = self._clock()
        if not _aware(value):
            raise YouTubeShortAuthorizationError("A timezone-aware trusted clock is required")
        return value.astimezone(timezone.utc)

    def _queue_row(self, identifier):
        row = self._conn.execute(
            "SELECT id, platform, plan_hash, shadow FROM deliveries WHERE id=?", (identifier,)
        ).fetchone()
        names = ("id", "platform", "plan_hash", "shadow")
        return None if row is None else dict(zip(names, tuple(row), strict=True))

    def _current(self, proof):
        now = self._now()
        paused = self._conn.execute(
            "SELECT 1 FROM platform_pauses WHERE platform='youtube'"
        ).fetchone()
        if (
            paused is not None
            or not proof.not_before <= now < proof.not_after
            or not now < proof.valid_until <= now + timedelta(minutes=15)
        ):
            raise YouTubeShortAuthorizationError(
                "YouTube paused, or the reel's evidence or window changed"
            )

    def _authorized(self, identifier) -> AuthorizedYouTubeShort:
        valid, proof = False, None
        try:
            proof = self._authorize(identifier) if self._authorize is not None else None
            row = self._queue_row(identifier)
            valid = (
                not self._conn.in_transaction
                and type(identifier) is int
                and identifier > 0
                and row is not None
                and row["platform"] == "youtube"
                and row["shadow"] == 0
                and isinstance(proof, AuthorizedYouTubeShort)
                and type(proof.delivery_id) is int
                and proof.delivery_id == identifier
                and proof.queue_plan_hash == row["plan_hash"]
                and _matches(_CHANNEL, proof.channel_id)
                and all(
                    _matches(_HEX, getattr(proof, field))
                    for field in ("plan_sha256", "receipt_sha256", "nonce", "media_sha256")
                )
                and type(proof.item_index) is int
                and 0 <= proof.item_index < 20
                and isinstance(proof.caption, str)
                and len(proof.caption) <= 4000
                and _day(proof.recording_date)
                and type(proof.video_bytes) is bytes
                and 0 < len(proof.video_bytes) <= MAX_VIDEO_BYTES
                and hashlib.sha256(proof.video_bytes).hexdigest() == proof.media_sha256
                and proof.kind == "VIDEO"
                and proof.audience == "public"
                and proof.media_purpose == "publication_master"
                and all(
                    _aware(getattr(proof, field))
                    for field in ("scheduled_at", "not_before", "not_after", "valid_until")
                )
            )
            if valid:
                self._current(proof)
        except Exception:  # noqa: BLE001 -- authority failures never imply permission
            valid = False
        if not valid:
            raise YouTubeShortAuthorizationError(
                "Fresh trusted authorization for this exact YouTube Short is required"
            )
        return proof

    # -- ledger ----------------------------------------------------------------

    def _row(self, identifier):
        row = youtube_short_attempt(self._conn, identifier)
        if row is None:
            return None
        valid = False
        try:
            binding = json.loads(row["binding"])
            valid = (
                _hash(row["binding"]) == row["binding_sha256"]
                and all(
                    binding[field] == row[field]
                    for field in ("delivery_id", "plan_sha256", "item_index", "channel_id")
                )
                and row["state"] in (START, UPLOAD_UNKNOWN, PUBLISHED, *SETTLED)
                and (
                    row["state"] != UPLOAD_UNKNOWN
                    or bool(row["upload_started_at"] and row["title"])
                )
                and (row["state"] != PUBLISHED or _matches(_VIDEO_ID, row["video_id"]))
            )
            if valid and row["state"] == PUBLISHED:
                receipt = json.loads(row["receipt"])
                valid = receipt == asdict(self._receipt(row, receipt["evidence"]))
        except (ValueError, TypeError, KeyError):
            valid = False
        if not valid:
            raise YouTubeShortPendingError("Retained YouTube Short identity is inconsistent")
        return row

    @staticmethod
    def _receipt(row, evidence) -> YouTubeShortReceipt:
        value = json.loads(row["binding"])
        return YouTubeShortReceipt(
            channel_id=row["channel_id"],
            video_id=row["video_id"],
            plan_sha256=value["plan_sha256"],
            receipt_sha256=value["receipt_sha256"],
            nonce=value["nonce"],
            item_index=value["item_index"],
            media_sha256=value["media_sha256"],
            privacy=row["privacy"] or "",
            publish_at=row["publish_at"] or "",
            evidence=evidence,
            url=f"https://youtu.be/{row['video_id']}",
        )

    def _move(self, identifier, before, after, **columns):
        names = "".join(f",{name}=?" for name in columns)
        with self._conn:
            changed = self._conn.execute(
                f"UPDATE youtube_short_attempts SET state=?{names} "  # noqa: S608
                "WHERE delivery_id=? AND state=?",
                (after, *columns.values(), identifier, before),
            ).rowcount
        if changed != 1:
            raise YouTubeShortPendingError("YouTube Short attempt changed; reconcile it")

    def _settle(self, identifier, state, reason, *, proof=None) -> NoReturn:
        """Record a settled attempt with nothing posted, and say why (raised)."""
        reason = " ".join(str(reason).split())[:300]
        with self._conn:
            if proof is not None and youtube_short_attempt(self._conn, identifier) is None:
                binding = _binding(proof)
                self._conn.execute(
                    "INSERT INTO youtube_short_attempts (delivery_id,plan_sha256,item_index,"
                    "channel_id,binding,binding_sha256,state,reason) VALUES (?,?,?,?,?,?,?,?)",
                    (identifier, proof.plan_sha256, proof.item_index, proof.channel_id,
                     binding, _hash(binding), state, reason),
                )  # fmt: skip
            else:
                self._conn.execute(
                    "UPDATE youtube_short_attempts SET state=?, reason=? "
                    "WHERE delivery_id=? AND state NOT IN (?,?,?,?)",
                    (state, reason, identifier, PUBLISHED, *SETTLED),
                )
        raise YouTubeShortNotPostedError(state, reason)

    # -- reads -----------------------------------------------------------------

    def _service(self):
        """The uploader's API service; building it loads and may refresh the token."""
        try:
            return self._client._build_service()
        except Exception as exc:  # noqa: BLE001 -- no service, nothing sent
            raise (
                YouTubeShortAuthBlockedError
                if youtube_auth_refused(exc)
                else YouTubeShortPendingError
            )("YouTube could not be reached with the channel's token; nothing sent") from None

    def _read(self, read, message):
        """Run one read; a refused token is told apart, anything else decides nothing."""
        try:
            return read()
        except Exception as exc:  # noqa: BLE001 -- an unknown read decides nothing
            raise (
                YouTubeShortAuthBlockedError
                if youtube_auth_refused(exc)
                else YouTubeShortPendingError
            )(message) from None

    def _check_channel(self, service, proof):
        """The token's own channel must be the approved one."""
        answer = self._read(
            lambda: service.channels().list(part="id", mine=True).execute(),
            "The token's YouTube channel could not be read; nothing sent",
        )
        items = (answer or {}).get("items") or []
        if len(items) != 1 or items[0].get("id") != proof.channel_id:
            raise YouTubeShortAuthorizationError(
                "The YouTube token is not the approved channel's; nothing sent"
            )

    def _owned(self, identifier):
        """Videos another attempt already holds: never adopted for this one."""
        return {
            r[0]
            for r in self._conn.execute(
                "SELECT video_id FROM youtube_short_attempts "
                "WHERE delivery_id<>? AND video_id IS NOT NULL",
                (identifier,),
            )
        }

    # -- delivery --------------------------------------------------------------

    def deliver(self, identifier: int) -> YouTubeShortReceipt:
        if self._conn.in_transaction:
            raise YouTubeShortPendingError("YouTube Short delivery needs its own transaction")
        row = self._row(identifier)
        if row is not None:
            if row["state"] == PUBLISHED:
                return YouTubeShortReceipt(**json.loads(row["receipt"]))
            if row["state"] in SETTLED:
                raise YouTubeShortNotPostedError(row["state"], row["reason"] or "")
            if row["state"] == UPLOAD_UNKNOWN:
                return self.reconcile(identifier)
        # No insert was ever sent: a fresh authorization may carry on.
        proof = self._authorized(identifier)
        binding = _binding(proof)
        if row is not None and row["binding"] != binding:
            raise YouTubeShortPendingError("Approved identity changed; reconcile it")
        try:
            text = short_text(proof.caption, proof.recording_date)
        except ValueError as exc:
            self._settle(identifier, NOT_SENT, f"no YouTube Short text: {exc}", proof=proof)
        with tempfile.TemporaryDirectory(prefix="yt-short-") as work:
            # The uploader admits only canonical names; a day reel's is the same.
            path = Path(work) / day_reels.RENDER_NAME
            path.write_bytes(proof.video_bytes)
            self._gate(identifier, proof, path)
            self._preflight(identifier, proof, path)
            service = self._service()
            self._check_channel(service, proof)
            if row is None:
                self._duplicate_check(identifier, proof, service, text.title)
            try:
                refuse_if_held()
            except PublishHeldError as exc:
                raise YouTubeShortHeldError(f"{exc}; nothing sent") from None
            if row is None:
                self._begin(identifier, proof, binding)
            refreshed = self._authorized(identifier)
            if _binding(refreshed) != binding:
                raise YouTubeShortPendingError("Approved identity changed; reconcile it")
            self._current(refreshed)  # the last boundary before the public write
            now = self._now()
            publish_at, privacy = upload_schedule(refreshed.scheduled_at, now)
            self._move(
                identifier, START, UPLOAD_UNKNOWN,
                upload_started_at=now.isoformat(), title=text.title, privacy=privacy,
                publish_at=publish_at.isoformat() if publish_at else None,
            )  # fmt: skip
            self._upload(identifier, path, text, publish_at, privacy, refreshed)
        return self.reconcile(identifier)

    def _gate(self, identifier, proof, path):
        """Only a Short is sent: vertical or square, within the Shorts length."""
        try:
            media = self._probe(path)
            problem = day_reels.short_problem(media)
        except Exception as exc:  # noqa: BLE001 -- a local ffprobe of the approved file
            problem = f"the reel could not be read ({type(exc).__name__})"
        if problem:
            self._settle(identifier, NOT_SENT, problem, proof=proof)

    def _preflight(self, identifier, proof, path):
        """The uploader's own name check, before the checkpoint: a name it would
        refuse is settled here, so an insert is never left looking unknown."""
        try:
            pattern = get_config().drive.youtube_upload_filename_pattern
            admitted = re.match(pattern, path.name) is not None
        except Exception as exc:  # noqa: BLE001 -- local config; nothing sent
            self._settle(
                identifier, NOT_SENT,
                f"the uploader's config could not be read ({type(exc).__name__})", proof=proof,
            )  # fmt: skip
        if not admitted:
            self._settle(
                identifier, NOT_SENT,
                f"the uploader admits no file named {path.name}", proof=proof,
            )  # fmt: skip

    def _upload(self, identifier, path, text, publish_at, privacy, proof):
        try:
            video_id = self._client.upload_video(
                path,
                title=text.title,
                description=text.description,
                tags=list(text.tags),
                category_id=CATEGORY,
                publish_at=publish_at,
                privacy=privacy,
                recording_date=proof.recording_date,
            )
        except PublishHeldError as exc:
            # Refused before videos.insert: nothing was sent, the attempt goes back.
            self._move(
                identifier, UPLOAD_UNKNOWN, START,
                upload_started_at=None, title=None, privacy=None, publish_at=None,
            )  # fmt: skip
            raise YouTubeShortHeldError(f"{exc}; nothing sent") from None
        except YouTubeQuotaError as exc:
            self._settle(
                identifier, NOT_SENT, f"YouTube refused the upload ({exc.reason}); nothing uploaded"
            )
        except PublicationGateError as exc:
            self._settle(identifier, NOT_SENT, f"{exc}; nothing uploaded")
        except Exception as exc:  # noqa: BLE001 -- the outcome is unknown: read, never resend
            if youtube_auth_refused(exc):
                raise YouTubeShortAuthBlockedError(
                    "YouTube refused the token at upload; reconcile without retry"
                ) from None
        else:
            if _matches(_VIDEO_ID, video_id):
                with self._conn:
                    self._conn.execute(
                        "UPDATE youtube_short_attempts SET video_id=? "
                        "WHERE delivery_id=? AND state=? AND video_id IS NULL",
                        (video_id, identifier, UPLOAD_UNKNOWN),
                    )

    def _duplicate_check(self, identifier, proof, service, title):
        """Posted once: a title already among the channel's newest uploads settles it."""
        recent = self._read(
            lambda: list_uploads(service, limit=RECENT_UPLOADS),
            "The channel's newest uploads could not be read; nothing sent",
        )
        found = [u.video_id for u in recent if u.title == title]
        if found:
            self._settle(
                identifier, ALREADY_LIVE,
                f"YouTube already shows this title (video {found[0]}); nothing sent",
                proof=proof,
            )  # fmt: skip

    def _begin(self, identifier, proof, binding):
        conflict = False
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            self._current(proof)  # recheck after any database-lock wait
            self._conn.execute(
                "INSERT INTO youtube_short_attempts (delivery_id,plan_sha256,item_index,"
                "channel_id,binding,binding_sha256,state) VALUES (?,?,?,?,?,?,?)",
                (identifier, proof.plan_sha256, proof.item_index, proof.channel_id,
                 binding, _hash(binding), START),
            )  # fmt: skip
            self._conn.commit()
        except sqlite3.IntegrityError:
            self._conn.rollback()
            conflict = True
        except BaseException:
            self._conn.rollback()
            raise
        if conflict:
            raise YouTubeShortPendingError("This delivery or signed item already has an attempt")

    # -- reconciliation (reads only) -------------------------------------------

    def reconcile(self, identifier: int) -> YouTubeShortReceipt:
        """Only reads: the uploaded Short by its id, else among the channel's newest uploads."""
        if self._conn.in_transaction:
            raise YouTubeShortPendingError("Reconciliation needs its own transaction")
        row = self._row(identifier)
        if row is None:
            raise YouTubeShortPendingError("YouTube Short identity unknown")
        if row["state"] == PUBLISHED:
            return YouTubeShortReceipt(**json.loads(row["receipt"]))
        if row["state"] in SETTLED:
            raise YouTubeShortNotPostedError(row["state"], row["reason"] or "")
        if row["state"] != UPLOAD_UNKNOWN:
            raise YouTubeShortPendingError("YouTube Short upload not started")
        started = datetime.fromisoformat(row["upload_started_at"])
        service = self._service()
        message = "YouTube Short upload unconfirmed; read again later"
        if row["video_id"]:
            answer = self._read(
                lambda: service.videos().list(part="status,snippet", id=row["video_id"]).execute(),
                message,
            )
            items = (answer or {}).get("items") or []
            found = [row["video_id"]] if any(i.get("id") == row["video_id"] for i in items) else []
        else:
            recent = self._read(lambda: list_uploads(service, limit=RECENT_UPLOADS), message)
            owned = self._owned(identifier)
            found = [
                u.video_id
                for u in recent
                if u.title == row["title"]
                and u.video_id not in owned
                and (_instant(u.published_at) or started - 2 * FIND_SKEW) >= started - FIND_SKEW
            ]
        if len(found) == 1:
            evidence = "upload_confirmed" if row["video_id"] else "found_after_unknown"
            return self._confirm(identifier, found[0], evidence)
        if self._now() - started > RECONCILE_WINDOW:
            self._settle(
                identifier, UNCONFIRMED,
                f"upload sent at {started.isoformat()} and not found on the channel since",
            )  # fmt: skip
        raise YouTubeShortPendingError(message)

    def _confirm(self, identifier, video_id, evidence):
        if not _matches(_VIDEO_ID, video_id):
            raise YouTubeShortPendingError("YouTube video id unreadable")
        row = dict(self._row(identifier), video_id=video_id)
        receipt = self._receipt(row, evidence)
        with self._conn:
            self._conn.execute(
                "UPDATE youtube_short_attempts SET state=?, video_id=?, receipt=? "
                "WHERE delivery_id=? AND state=? AND (video_id IS NULL OR video_id=?)",
                (PUBLISHED, video_id, _json(asdict(receipt)), identifier, UPLOAD_UNKNOWN,
                 video_id),
            )  # fmt: skip
        stored = self._row(identifier)
        if stored["state"] != PUBLISHED:
            raise YouTubeShortPendingError("YouTube Short attempt changed; reconcile it")
        log.info("youtube short: delivery %s live as %s", identifier, video_id)
        return YouTubeShortReceipt(**json.loads(stored["receipt"]))
