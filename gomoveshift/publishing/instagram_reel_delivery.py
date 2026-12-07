"""Explicitly injected Instagram reel delivery: the media bridge's reel, on Instagram.

Owner, 2026-12-05: every reel goes to Facebook, Instagram and YouTube Shorts, and
every post and reel reaches the Facebook and Instagram stories, enforced in code.
The media bridge posts a Picker video to Facebook (``facebook_reel_delivery``);
this consumer posts the same approved reel to Instagram as a reel, through the
existing Graph client (``instagram_adapter.InstagramReelsAdapter``: a resumable
``media_type=REELS`` container, the bytes to ``rupload.facebook.com``, the live
publishing-limit read, then ``media_publish``). No public address is needed.

It keeps the bridge's rules, as ``facebook_reel_delivery`` does:

- nothing is written without a fresh trusted authorization for this exact reel
  (``authorize``), re-read right before the one public write;
- the one public write, ``media_publish``, is checkpointed before it is sent and
  never replayed. A publish with no answer is looked for among the account's
  newest media (same caption, published after the checkpoint); exactly one match
  is adopted, none or several hold it, and past :data:`RECONCILE_WINDOW` it is
  settled ``unconfirmed`` (``InstagramReelNotPostedError``), never sent again;
- before a first container, the account's newest media are read: a reel or post
  already carrying this exact caption settles the attempt ``already_live`` and
  nothing is sent (posted once);
- containers are private and expire on their own, so a failed upload or a
  container Meta refused starts over on a fresh one (``UPLOAD_ATTEMPTS`` in all);
- each settled outcome is recorded once in ``instagram_reel_attempts``: the
  binding (proof) with its sha256, and on success the receipt. As with the
  bridge's Facebook reel, the ledger is the record: the queue row is only the
  delivery's identity (its project and index key the reel's story).

``story`` is the reel's Instagram story step (``meta_surfaces.reel_story_step``
for ``instagram``), run once, when the reel is first confirmed published.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, NoReturn

from .. import reel_title
from ..instagram_hashtags import InstagramHashtagCapError, assert_instagram_hashtags_within_cap
from .ig_media_scan import parse_ts
from .instagram_adapter import (
    CONTAINER_READY_POLL_S,
    CONTAINER_READY_TIMEOUT_S,
    UPLOAD_ATTEMPTS,
    UPLOAD_RETRY_BACKOFF_S,
    ContainerHandle,
    InstagramPublishingLimitError,
    InstagramReelsAdapter,
)
from .instagram_photo_client import CAPTION_LIMIT
from .instagram_reels_spec import ReelsSpecError, make_in_spec_bytes
from .meta_surfaces import story_after_publish
from .models import InstagramPayload
from .queue import is_auth_blocked

log = logging.getLogger(__name__)

#: Ledger states. ``start_unknown`` and ``container``: no publish was ever sent,
#: so a fresh authorization may carry on (a new container). ``publish_unknown``:
#: ``media_publish`` was sent, so only reads follow. The rest are settled.
START, CONTAINER, PUBLISH_UNKNOWN, PUBLISHED = (
    "start_unknown",
    "container",
    "publish_unknown",
    "published",
)
NOT_SENT, ALREADY_LIVE, UNCONFIRMED = "not_sent", "already_live", "unconfirmed"
SETTLED = (NOT_SENT, ALREADY_LIVE, UNCONFIRMED)
#: How long a publish with no answer is looked for before it is settled
#: ``unconfirmed`` (one alert, never a second publish).
RECONCILE_WINDOW = timedelta(hours=2)
#: How long before the checkpoint a found reel may be timestamped (clock skew).
FIND_SKEW = timedelta(minutes=2)
#: The newest media read for the duplicate check and a lost publish.
RECENT_MEDIA = 25
MAX_VIDEO_BYTES = 512 * 1024 * 1024
_HEX = r"[0-9a-f]{64}"
_ID = r"[0-9]{1,200}"


class InstagramReelAuthorizationError(Exception):
    """No new provider operation has been authorized."""


class InstagramReelPendingError(Exception):
    """Not posted yet, or not confirmed: a started publish is never repeated."""


class InstagramReelAuthBlockedError(InstagramReelPendingError):
    """Still held, and Instagram refused the token: the caller pauses Instagram."""

    queue_state = "auth_blocked"


class InstagramReelNotPostedError(Exception):
    """Settled with no confirmed reel (``state``: not_sent, already_live or
    unconfirmed). Never asked again: the caller says it once."""

    def __init__(self, state: str, reason: str):
        super().__init__(f"Instagram reel {state}: {reason}")
        self.state, self.reason = state, reason


@dataclass(frozen=True, slots=True)
class AuthorizedInstagramReel:
    """Trusted verifier output for one approved reel on one Instagram account."""

    delivery_id: int
    queue_plan_hash: str
    plan_sha256: str
    receipt_sha256: str
    nonce: str
    item_index: int
    ig_user_id: str
    caption: str
    media_sha256: str
    video_bytes: bytes
    not_before: datetime
    not_after: datetime
    valid_until: datetime
    kind: str
    audience: str
    media_purpose: str


@dataclass(frozen=True, slots=True)
class InstagramReelReceipt:
    ig_user_id: str
    media_id: str
    plan_sha256: str
    receipt_sha256: str
    nonce: str
    item_index: int
    media_sha256: str
    evidence: str
    permalink: str


def init_instagram_reel_ledger(conn) -> None:
    """Explicit additive initialization; preserve any caller transaction."""
    conn.execute("SAVEPOINT instagram_reel_schema")
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS instagram_reel_attempts (
            delivery_id INTEGER PRIMARY KEY, plan_sha256 TEXT NOT NULL,
            item_index INTEGER NOT NULL, ig_user_id TEXT NOT NULL,
            binding TEXT NOT NULL, binding_sha256 TEXT NOT NULL, state TEXT NOT NULL,
            container_id TEXT, publish_started_at TEXT, media_id TEXT, receipt TEXT,
            reason TEXT, UNIQUE(plan_sha256, item_index)
        )""")
    except BaseException:
        conn.execute("ROLLBACK TO instagram_reel_schema")
        conn.execute("RELEASE instagram_reel_schema")
        raise
    conn.execute("RELEASE instagram_reel_schema")


def instagram_reel_attempt(conn, delivery_id: int) -> dict | None:
    """The ledger row of one delivery, as stored (``binding``/``receipt`` JSON text)."""
    cursor = conn.execute(
        "SELECT * FROM instagram_reel_attempts WHERE delivery_id=?", (delivery_id,)
    )
    value = cursor.fetchone()
    if value is None:
        return None
    return dict(zip((f[0] for f in cursor.description), tuple(value), strict=True))


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _aware(value):
    return isinstance(value, datetime) and value.utcoffset() is not None


def _binding(proof: AuthorizedInstagramReel) -> str:
    fields = (
        "delivery_id queue_plan_hash plan_sha256 receipt_sha256 nonce item_index "
        "ig_user_id caption media_sha256 kind audience media_purpose"
    ).split()
    value = {field: getattr(proof, field) for field in fields}
    for field in ("not_before", "not_after"):
        value[field] = getattr(proof, field).astimezone(timezone.utc).isoformat()
    return _json(value)


def _caption(media: dict) -> str:
    return str(media.get("caption") or "")


class InstagramReelDelivery:
    """A durable consumer for one approved reel, with a dedicated local ledger.

    The caller binds ``delivery_id`` (a queue row on ``instagram``) to its
    approval in ``authorize`` and supplies a qualified, non-retrying client.
    ``prepare_video`` makes the Instagram file (default: the Reels in-spec
    transcode, ``instagram_reels_spec.make_in_spec_bytes``); it runs before any
    container, so a file Instagram would refuse sends nothing."""

    def __init__(
        self,
        conn,
        client: InstagramReelsAdapter,
        *,
        authorize: Callable[[int], AuthorizedInstagramReel] | None = None,
        clock: Callable[[], datetime] | None = None,
        story: Callable | None = None,
        prepare_video: Callable[[bytes], bytes] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self._conn, self._client, self._authorize = conn, client, authorize
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._story, self._prepare = story, prepare_video or make_in_spec_bytes
        self._sleep, self._monotonic = sleep, monotonic
        init_instagram_reel_ledger(conn)
        conn.commit()

    # -- authority -------------------------------------------------------------

    def _now(self):
        value = self._clock()
        if not _aware(value):
            raise InstagramReelAuthorizationError("A timezone-aware trusted clock is required")
        return value.astimezone(timezone.utc)

    def _queue_row(self, identifier):
        row = self._conn.execute(
            "SELECT id, project_name, short_index, platform, plan_hash, shadow, status "
            "FROM deliveries WHERE id=?",
            (identifier,),
        ).fetchone()
        return None if row is None else dict(zip(
            ("id", "project_name", "short_index", "platform", "plan_hash", "shadow", "status"),
            tuple(row), strict=True,
        ))  # fmt: skip

    def _current(self, proof):
        now = self._now()
        paused = self._conn.execute(
            "SELECT 1 FROM platform_pauses WHERE platform='instagram'"
        ).fetchone()
        if (
            paused is not None
            or self._client.account_id != proof.ig_user_id
            or not proof.not_before <= now < proof.not_after
            or not now < proof.valid_until <= now + timedelta(minutes=15)
        ):
            raise InstagramReelAuthorizationError(
                "Instagram paused, or the reel's account, evidence or window changed"
            )

    def _authorized(self, identifier) -> AuthorizedInstagramReel:
        valid, proof = False, None
        try:
            proof = self._authorize(identifier) if self._authorize is not None else None
            row = self._queue_row(identifier)
            valid = (
                not self._conn.in_transaction
                and type(identifier) is int
                and identifier > 0
                and row is not None
                and row["platform"] == "instagram"
                and row["shadow"] == 0
                and isinstance(proof, AuthorizedInstagramReel)
                and type(proof.delivery_id) is int
                and proof.delivery_id == identifier
                and proof.queue_plan_hash == row["plan_hash"]
                and _matches(_ID, proof.ig_user_id)
                and all(
                    _matches(_HEX, getattr(proof, field))
                    for field in ("plan_sha256", "receipt_sha256", "nonce", "media_sha256")
                )
                and type(proof.item_index) is int
                and 0 <= proof.item_index < 20
                and isinstance(proof.caption, str)
                and len(proof.caption) <= 4000
                and type(proof.video_bytes) is bytes
                and 0 < len(proof.video_bytes) <= MAX_VIDEO_BYTES
                and hashlib.sha256(proof.video_bytes).hexdigest() == proof.media_sha256
                and proof.kind == "VIDEO"
                and proof.audience == "public"
                and proof.media_purpose == "publication_master"
                and all(
                    _aware(getattr(proof, field))
                    for field in ("not_before", "not_after", "valid_until")
                )
            )
            if valid:
                self._current(proof)
        except Exception:  # noqa: BLE001 -- authority failures never imply permission
            valid = False
        if not valid:
            raise InstagramReelAuthorizationError(
                "Fresh trusted authorization for this exact Instagram reel is required"
            )
        return proof

    # -- ledger ----------------------------------------------------------------

    def _row(self, identifier):
        row = instagram_reel_attempt(self._conn, identifier)
        if row is None:
            return None
        valid = False
        try:
            binding = json.loads(row["binding"])
            valid = (
                _hash(row["binding"]) == row["binding_sha256"]
                and all(
                    binding[field] == row[field]
                    for field in ("delivery_id", "plan_sha256", "item_index", "ig_user_id")
                )
                and row["state"] in (START, CONTAINER, PUBLISH_UNKNOWN, PUBLISHED, *SETTLED)
                and (row["state"] != PUBLISH_UNKNOWN or bool(row["publish_started_at"]))
                and (row["state"] != PUBLISHED or _matches(_ID, row["media_id"]))
            )
            if valid and row["state"] == PUBLISHED:
                receipt = json.loads(row["receipt"])
                expected = self._receipt(row, receipt["evidence"], receipt["permalink"])
                valid = receipt == asdict(expected)
        except (ValueError, TypeError, KeyError):
            valid = False
        if not valid:
            raise InstagramReelPendingError("Retained Instagram reel identity is inconsistent")
        return row

    @staticmethod
    def _receipt(row, evidence, permalink) -> InstagramReelReceipt:
        value = json.loads(row["binding"])
        return InstagramReelReceipt(
            ig_user_id=row["ig_user_id"],
            media_id=row["media_id"],
            plan_sha256=value["plan_sha256"],
            receipt_sha256=value["receipt_sha256"],
            nonce=value["nonce"],
            item_index=value["item_index"],
            media_sha256=value["media_sha256"],
            evidence=evidence,
            permalink=permalink,
        )

    def _move(self, identifier, before, after, **columns):
        names = "".join(f",{name}=?" for name in columns)
        with self._conn:
            changed = self._conn.execute(
                f"UPDATE instagram_reel_attempts SET state=?{names} "  # noqa: S608
                "WHERE delivery_id=? AND state=?",
                (after, *columns.values(), identifier, before),
            ).rowcount
        if changed != 1:
            raise InstagramReelPendingError("Instagram reel attempt changed; reconcile it")

    def _settle(self, identifier, state, reason, *, proof=None) -> NoReturn:
        """Record a settled attempt with nothing posted, and say why (raised)."""
        reason = " ".join(str(reason).split())[:300]
        with self._conn:
            if proof is not None and instagram_reel_attempt(self._conn, identifier) is None:
                binding = _binding(proof)
                self._conn.execute(
                    "INSERT INTO instagram_reel_attempts (delivery_id,plan_sha256,item_index,"
                    "ig_user_id,binding,binding_sha256,state,reason) VALUES (?,?,?,?,?,?,?,?)",
                    (identifier, proof.plan_sha256, proof.item_index, proof.ig_user_id,
                     binding, _hash(binding), state, reason),
                )  # fmt: skip
            else:
                self._conn.execute(
                    "UPDATE instagram_reel_attempts SET state=?, reason=? "
                    "WHERE delivery_id=? AND state NOT IN (?,?,?,?)",
                    (state, reason, identifier, PUBLISHED, *SETTLED),
                )
        raise InstagramReelNotPostedError(state, reason)

    # -- delivery --------------------------------------------------------------

    def deliver(self, identifier: int) -> InstagramReelReceipt:
        if self._conn.in_transaction:
            raise InstagramReelPendingError("Instagram reel delivery needs its own transaction")
        row = self._row(identifier)
        if row is not None:
            if row["state"] == PUBLISHED:
                return InstagramReelReceipt(**json.loads(row["receipt"]))
            if row["state"] in SETTLED:
                raise InstagramReelNotPostedError(row["state"], row["reason"] or "")
            if row["state"] == PUBLISH_UNKNOWN:
                return self.reconcile(identifier)
        # No publish was ever sent: a fresh authorization may carry on.
        proof = self._authorized(identifier)
        binding = _binding(proof)
        if row is not None and row["binding"] != binding:
            raise InstagramReelPendingError("Approved identity changed; reconcile it")
        if len(proof.caption) > CAPTION_LIMIT:
            self._settle(
                identifier, NOT_SENT,
                f"caption is {len(proof.caption)} characters; Instagram takes {CAPTION_LIMIT}",
                proof=proof,
            )  # fmt: skip
        try:  # refused, never trimmed: the builders trim
            assert_instagram_hashtags_within_cap(proof.caption)
        except InstagramHashtagCapError as exc:
            self._settle(identifier, NOT_SENT, str(exc), proof=proof)
        # A caption whose first line is only a place is never sent (owner, 2026-12-06).
        lead = reel_title.caption_lead_problem(proof.caption, where="Instagram first line")
        if lead:
            self._settle(identifier, NOT_SENT, lead, proof=proof)
        if row is None:
            self._duplicate_check(identifier, proof)
        try:
            data = self._prepare(proof.video_bytes)
        except ReelsSpecError as exc:
            self._settle(identifier, NOT_SENT, f"no in-spec Instagram file: {exc}", proof=proof)
        if not isinstance(data, bytes) or not 0 < len(data) <= MAX_VIDEO_BYTES:
            self._settle(identifier, NOT_SENT, "no in-spec Instagram file", proof=proof)
        if row is None:
            self._begin(identifier, proof, binding)
            row = self._row(identifier)
        failed = refused = limited = False
        try:
            container = self._container(identifier, row["state"], proof, data)
            refreshed = self._authorized(identifier)
            if _binding(refreshed) != binding:
                raise ValueError("approved identity changed")
            self._current(refreshed)  # the last boundary before the public write
            self._client.check_publishing_limit()  # live, right before the one write
            self._move(
                identifier, CONTAINER, PUBLISH_UNKNOWN, publish_started_at=self._now().isoformat()
            )
        except (InstagramReelAuthBlockedError, InstagramReelPendingError):
            raise
        except InstagramPublishingLimitError:
            failed = limited = True
        except Exception as exc:  # noqa: BLE001 -- nothing was published
            failed, refused = True, is_auth_blocked(exc)
        if failed:
            raise (InstagramReelAuthBlockedError if refused else InstagramReelPendingError)(
                "Instagram publishing limit reached; nothing published"
                if limited
                else "Instagram reel not sent; nothing published"
            )
        try:
            media = self._client.publish_media(container)
        except Exception as exc:  # noqa: BLE001 -- the outcome is unknown: read, never resend
            if is_auth_blocked(exc):
                raise InstagramReelAuthBlockedError(
                    "Instagram refused the token at publish; reconcile without retry"
                ) from None
        else:
            if _matches(_ID, media):
                with self._conn:
                    self._conn.execute(
                        "UPDATE instagram_reel_attempts SET media_id=? "
                        "WHERE delivery_id=? AND state=? AND media_id IS NULL",
                        (media, identifier, PUBLISH_UNKNOWN),
                    )
        return self.reconcile(identifier)

    def _duplicate_check(self, identifier, proof):
        """Posted once: a caption already on the account's newest media settles it."""
        if not proof.caption.strip():
            return
        try:
            recent = self._client.list_recent_media(limit=RECENT_MEDIA)
        except Exception as exc:  # noqa: BLE001 -- no read, no first write
            raise (
                InstagramReelAuthBlockedError if is_auth_blocked(exc) else InstagramReelPendingError
            )("Instagram's newest media could not be read; nothing sent") from None
        found = [
            str(m.get("id") or "")
            for m in recent
            if _caption(m) == proof.caption and m.get("media_product_type") != "STORY"
        ]
        if found:
            self._settle(
                identifier, ALREADY_LIVE,
                f"Instagram already shows this caption (media {found[0]}); nothing sent",
                proof=proof,
            )  # fmt: skip

    def _begin(self, identifier, proof, binding):
        conflict = False
        try:
            self._conn.execute("BEGIN IMMEDIATE")
            self._current(proof)  # recheck after any database-lock wait
            self._conn.execute(
                "INSERT INTO instagram_reel_attempts (delivery_id,plan_sha256,item_index,"
                "ig_user_id,binding,binding_sha256,state) VALUES (?,?,?,?,?,?,?)",
                (identifier, proof.plan_sha256, proof.item_index, proof.ig_user_id,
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
            raise InstagramReelPendingError("This delivery or signed item already has an attempt")

    def _container(self, identifier, state, proof, data) -> str:
        """A FINISHED private container holding ``data``, recorded on the ledger.
        A failed upload or a container Meta refused starts over on a fresh one;
        none of them is ever published, so starting over never duplicates."""
        for attempt in range(1, UPLOAD_ATTEMPTS + 1):
            self._current(proof)
            try:
                handle = self._client.create_container(InstagramPayload(caption=proof.caption))
                if not isinstance(handle, ContainerHandle) or not _matches(
                    _ID, handle.container_id
                ):
                    raise ValueError("container identity unavailable")
                self._move(identifier, state, CONTAINER, container_id=handle.container_id)
                state = CONTAINER
                self._client.upload_video(handle.upload_url, data)
                if self._await_ready(handle.container_id):
                    return handle.container_id
            except InstagramReelPendingError:
                raise
            except Exception as exc:  # noqa: BLE001 -- private container; a fresh one is the retry
                if is_auth_blocked(exc):
                    raise InstagramReelAuthBlockedError(
                        "Instagram refused the token; nothing published"
                    ) from None
            if attempt < UPLOAD_ATTEMPTS:
                self._sleep(UPLOAD_RETRY_BACKOFF_S * attempt)
        raise InstagramReelPendingError(
            f"Instagram did not take the reel's file in {UPLOAD_ATTEMPTS} tries; nothing published"
        )

    def _await_ready(self, container_id) -> bool:
        """True once FINISHED; False when Meta refused or expired it (start over).
        Still processing at the bound holds the attempt (nothing published)."""
        deadline = self._monotonic() + CONTAINER_READY_TIMEOUT_S
        while True:
            code = self._client.check_container_status(container_id).get("status_code")
            if code == "FINISHED":
                return True
            if code in ("ERROR", "EXPIRED", "PUBLISHED"):
                return False
            if self._monotonic() >= deadline:
                raise InstagramReelPendingError(
                    f"Instagram container still processing after {CONTAINER_READY_TIMEOUT_S}s; "
                    "nothing published"
                )
            self._sleep(CONTAINER_READY_POLL_S)

    # -- reconciliation (reads only) -------------------------------------------

    def reconcile(self, identifier: int) -> InstagramReelReceipt:
        """Only reads: the published reel among the account's newest media."""
        if self._conn.in_transaction:
            raise InstagramReelPendingError("Reconciliation needs its own transaction")
        row = self._row(identifier)
        if row is None:
            raise InstagramReelPendingError("Instagram reel identity unknown")
        if row["state"] == PUBLISHED:
            return InstagramReelReceipt(**json.loads(row["receipt"]))
        if row["state"] in SETTLED:
            raise InstagramReelNotPostedError(row["state"], row["reason"] or "")
        if row["state"] != PUBLISH_UNKNOWN or row["ig_user_id"] != self._client.account_id:
            raise InstagramReelPendingError("Instagram reel publish not started or account changed")
        started = datetime.fromisoformat(row["publish_started_at"])
        caption = json.loads(row["binding"])["caption"]
        try:
            recent = self._client.list_recent_media(limit=RECENT_MEDIA)
        except Exception as exc:  # noqa: BLE001 -- an unknown read decides nothing
            raise (
                InstagramReelAuthBlockedError if is_auth_blocked(exc) else InstagramReelPendingError
            )("Instagram reel publication unconfirmed; read again later") from None
        if row["media_id"]:
            found = [m for m in recent if str(m.get("id") or "") == row["media_id"]]
        else:
            found = [
                m
                for m in recent
                if _caption(m) == caption
                and m.get("media_product_type") != "STORY"
                and (parse_ts(m.get("timestamp")) or started - 2 * FIND_SKEW) >= started - FIND_SKEW
            ]
        if len(found) == 1 and _caption(found[0]) == caption:
            media = found[0]
            evidence = "publish_confirmed" if row["media_id"] else "found_after_unknown"
            return self._confirm(identifier, row, str(media.get("id")), media, evidence)
        if self._now() - started > RECONCILE_WINDOW:
            self._settle(
                identifier, UNCONFIRMED,
                f"publish sent at {started.isoformat()} and not found on the account since",
            )  # fmt: skip
        raise InstagramReelPendingError("Instagram reel publication unconfirmed; read again later")

    def _confirm(self, identifier, row, media_id, media, evidence):
        if not _matches(_ID, media_id):
            raise InstagramReelPendingError("Instagram media id unreadable")
        permalink = str(media.get("permalink") or "")
        if not _matches(r"https://www\.instagram\.com/[!-~]{1,300}", permalink):
            permalink = ""
        live = self._now()
        receipt = self._receipt(dict(row, media_id=media_id), evidence, permalink)
        with self._conn:
            confirmed = self._conn.execute(
                "UPDATE instagram_reel_attempts SET state=?, media_id=?, receipt=? "
                "WHERE delivery_id=? AND state=? AND (media_id IS NULL OR media_id=?)",
                (PUBLISHED, media_id, _json(asdict(receipt)), identifier, PUBLISH_UNKNOWN,
                 media_id),
            ).rowcount  # fmt: skip
        published = InstagramReelReceipt(**json.loads(self._row(identifier)["receipt"]))
        if confirmed == 1 and self._story is not None:
            # story_after_publish never raises a story's failure: the reel stays
            # published, a refused token is told apart (the story pass pauses
            # Instagram), and the recorded reel is asked again by that pass.
            self._run_story(identifier, row, published, live)
        return published

    def _run_story(self, identifier, row, receipt, live):
        """The reel's Instagram story step, once, right after it is first confirmed:
        keyed on its queue row (project and index), its Graph id the reel's."""
        try:
            found = self._queue_row(identifier)
        except sqlite3.Error:
            found = None
        if found is None:
            log.warning(
                "instagram reel story: delivery %s has no queue row; no story recorded",
                identifier,
            )
            return
        binding = json.loads(row["binding"])
        story_after_publish(
            self._story,
            dict(
                id=identifier,
                project_name=found["project_name"],
                short_index=found["short_index"],
                platform_post_id=receipt.media_id,
                published_at=live.isoformat(),
            ),
            dict(caption=binding["caption"], media_sha256=binding["media_sha256"]),
            receipt.media_id,
        )
