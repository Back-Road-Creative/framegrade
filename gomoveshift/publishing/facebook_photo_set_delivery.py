"""Authorized multi-photo Page post ("gallery"): one post, 2-10 photos, one approval.

Facebook builds a multi-photo post in two kinds of write:

1. each photo is uploaded UNPUBLISHED (``upload_photo(..., published=False)``):
   nothing appears on the Page;
2. one ``{page}/feed`` POST attaches those photos and publishes the post. This
   is the only public write.

Every write is checkpointed before it is sent and never replayed when its answer
is lost, exactly like ``FacebookPhotoDelivery``: a child upload that started with
no photo id, or a post write that started with no post id, holds the delivery for
a person to look at. A child that never started, or a post that never started,
needs a fresh trusted authorization that matches the recorded request before it
is sent. Inject explicitly; no production CLI constructs this consumer.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from .facebook_photo_client import (
    FEED_POST_MAX_PHOTOS,
    FacebookPagePhotoClient,
    FeedPostReadbackUnknownError,
    FeedPostReceipt,
    FeedPostUnknownError,
    PhotoUploadReceipt,
    PhotoUploadUnknownError,
)
from .meta_status import NO_STATUS, status_of, with_status
from .meta_surfaces import story_after_publish
from .photo_alt import alt_for, snapshot_alts
from .queue import PUBLISHED_AT_PLATFORM_RECONCILED, _now_iso, acquire_lease, is_auth_blocked

PHOTO_SET_KIND = "facebook_page_photo_set"
STATUS_SET_STAGING = "awaiting_facebook_photo_set_post_id"
STATUS_SET_RECONCILE = "awaiting_facebook_photo_set_reconcile"
_HEX = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[0-9]+")


class PhotoSetAuthorizationError(Exception):
    """No new write is allowed; authority is missing, stale or mismatched."""


class PhotoSetPendingError(Exception):
    """Outcome is uncertain; retained attempts never authorize another POST."""


class PhotoSetAuthBlockedError(PhotoSetPendingError):
    """Still uncertain, and the Page token was refused: the drain pauses Facebook."""

    queue_state = "auth_blocked"


@dataclass(frozen=True, slots=True)
class AuthorizedPhotoSet:
    """Result of the trusted port, not itself proof of a signed approval.

    The port verifies the exact signed plan (a gallery of 2-10 photos), its
    consumed decision and fresh evidence, and captures the final bytes in the
    approved order.
    """

    delivery_id: int
    queue_plan_hash: str
    plan_sha256: str
    receipt_sha256: str
    nonce: str
    page_id: str
    caption: str
    media_sha256s: tuple[str, ...]
    jpegs: tuple[bytes, ...]
    valid_until: datetime
    kind: str
    timing: str
    audience: str
    media_purpose: str
    #: Alt text per photo, in order ("" for none); None from a port that has none.
    alt_texts: tuple[str, ...] | list[str] | None = None


def init_photo_set_ledger(conn) -> None:
    """Explicit additive initialization; preserve any caller transaction."""
    conn.execute("SAVEPOINT photo_set_schema")
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS facebook_photo_set_attempts (
            delivery_id INTEGER PRIMARY KEY, plan_sha256 TEXT NOT NULL UNIQUE,
            request_json TEXT NOT NULL, started_at TEXT NOT NULL,
            post_started_at TEXT, receipt_json TEXT
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS facebook_photo_set_children (
            delivery_id INTEGER NOT NULL, item_index INTEGER NOT NULL,
            media_sha256 TEXT NOT NULL, started_at TEXT NOT NULL, photo_id TEXT,
            PRIMARY KEY(delivery_id, item_index)
        )""")
    except BaseException:
        conn.execute("ROLLBACK TO photo_set_schema")
        conn.execute("RELEASE photo_set_schema")
        raise
    conn.execute("RELEASE photo_set_schema")


def photo_set_attempt(conn, delivery_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM facebook_photo_set_attempts WHERE delivery_id=?", (delivery_id,)
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["request"] = json.loads(result.pop("request_json"))
    receipt = result.pop("receipt_json")
    result["receipt"] = json.loads(receipt) if receipt else None
    result["children"] = {
        child["item_index"]: dict(child)
        for child in conn.execute(
            "SELECT * FROM facebook_photo_set_children WHERE delivery_id=? ORDER BY item_index",
            (delivery_id,),
        ).fetchall()
    }
    return result


def _begin(conn, delivery_id, owner, request, now) -> bool:
    if conn.in_transaction:
        raise ValueError("Photo set checkpoint requires its own transaction")
    if request["delivery_id"] != delivery_id or request["valid_until"] <= now:
        return False
    with conn:
        changed = conn.execute(
            "UPDATE deliveries SET status=?, upload_kind=?, upload_account=?, updated_at=? "
            "WHERE id=? AND platform='facebook' AND status='queued' AND shadow=0 "
            "AND plan_hash=? AND lease_owner=? AND lease_expires_at>? "
            "AND (scheduled_at IS NULL OR scheduled_at<=?) "
            "AND (next_attempt_at IS NULL OR next_attempt_at<=?) "
            "AND platform NOT IN (SELECT platform FROM platform_pauses) "
            "AND upload_kind IS NULL AND upload_account IS NULL "
            "AND platform_upload_id IS NULL AND platform_post_id IS NULL",
            (
                STATUS_SET_STAGING,
                PHOTO_SET_KIND,
                request["page_id"],
                now,
                delivery_id,
                request["queue_plan_hash"],
                owner,
                now,
                now,
                now,
            ),
        ).rowcount
        if changed != 1:
            return False
        conn.execute(
            "INSERT INTO facebook_photo_set_attempts "
            "(delivery_id,plan_sha256,request_json,started_at) VALUES (?,?,?,?)",
            (
                delivery_id,
                request["plan_sha256"],
                json.dumps(request, sort_keys=True, separators=(",", ":")),
                now,
            ),
        )
    return True


def _begin_child(conn, delivery_id, index, sha, now) -> bool:
    """Record that child ``index`` is about to be uploaded. False if it already started."""
    try:
        with conn:
            ok = conn.execute(
                "SELECT 1 FROM facebook_photo_set_attempts a JOIN deliveries d "
                "ON d.id=a.delivery_id WHERE a.delivery_id=? AND a.post_started_at IS NULL "
                "AND d.status=? AND d.upload_kind=?",
                (delivery_id, STATUS_SET_STAGING, PHOTO_SET_KIND),
            ).fetchone()
            if ok is None:
                return False
            conn.execute(
                "INSERT INTO facebook_photo_set_children "
                "(delivery_id,item_index,media_sha256,started_at) VALUES (?,?,?,?)",
                (delivery_id, index, sha, now),
            )
    except sqlite3.IntegrityError:  # an existing row means it already started
        return False
    return True


def _retain_child(conn, delivery_id, index, photo_id) -> bool:
    with conn:
        return (
            conn.execute(
                "UPDATE facebook_photo_set_children SET photo_id=? "
                "WHERE delivery_id=? AND item_index=? AND photo_id IS NULL",
                (photo_id, delivery_id, index),
            ).rowcount
            == 1
        )


def _begin_post(conn, delivery_id, count, now) -> bool:
    with conn:
        return (
            conn.execute(
                "UPDATE facebook_photo_set_attempts SET post_started_at=? "
                "WHERE delivery_id=? AND post_started_at IS NULL AND receipt_json IS NULL "
                "AND (SELECT count(*) FROM facebook_photo_set_children c "
                "     WHERE c.delivery_id=? AND c.photo_id IS NOT NULL)=?",
                (now, delivery_id, delivery_id, count),
            ).rowcount
            == 1
        )


def _retain_post(conn, delivery_id, receipt: dict) -> bool:
    with conn:
        changed = conn.execute(
            "UPDATE deliveries SET status=?, platform_upload_id=?, updated_at=? "
            "WHERE id=? AND status=? AND upload_kind=? AND upload_account=? "
            "AND platform_upload_id IS NULL AND platform_post_id IS NULL",
            (
                STATUS_SET_RECONCILE,
                receipt["post_id"],
                _now_iso(),
                delivery_id,
                STATUS_SET_STAGING,
                PHOTO_SET_KIND,
                receipt["page_id"],
            ),
        ).rowcount
        if changed != 1:
            return False
        if (
            conn.execute(
                "UPDATE facebook_photo_set_attempts SET receipt_json=? "
                "WHERE delivery_id=? AND receipt_json IS NULL AND post_started_at IS NOT NULL",
                (json.dumps(receipt, sort_keys=True), delivery_id),
            ).rowcount
            != 1
        ):
            raise ValueError("Photo set receipt checkpoint conflict")
    return True


def _confirm(conn, delivery_id, post_id, account) -> bool:
    now = _now_iso()
    with conn:
        return (
            conn.execute(
                "UPDATE deliveries SET status='published', platform_post_id=?, "
                "destination_account=?, published_at=?, published_at_source=?, updated_at=?, "
                "error_class=NULL, error_detail=NULL, lease_owner=NULL, lease_expires_at=NULL, "
                "next_attempt_at=NULL, next_attempt_reason=NULL "
                "WHERE id=? AND status=? AND upload_kind=? AND upload_account=? "
                "AND platform_upload_id=? AND EXISTS (SELECT 1 FROM facebook_photo_set_attempts "
                "WHERE delivery_id=deliveries.id AND receipt_json IS NOT NULL)",
                (
                    post_id,
                    account,
                    now,
                    PUBLISHED_AT_PLATFORM_RECONCILED,
                    now,
                    delivery_id,
                    STATUS_SET_RECONCILE,
                    PHOTO_SET_KIND,
                    account,
                    post_id,
                ),
            ).rowcount
            == 1
        )


def _request_snapshot(approved: AuthorizedPhotoSet) -> dict:
    snapshot = snapshot_alts(asdict(approved))
    snapshot.pop("jpegs")
    snapshot["media_sha256s"] = list(approved.media_sha256s)
    snapshot["valid_until"] = approved.valid_until.astimezone(timezone.utc).isoformat()
    return snapshot


_BOUND = ("queue_plan_hash", "plan_sha256", "receipt_sha256", "nonce", "page_id", "caption")


class FacebookPhotoSetDelivery:
    def __init__(
        self,
        conn,
        client: FacebookPagePhotoClient,
        *,
        authorize: Callable[[dict], AuthorizedPhotoSet] | None = None,
        worker_id: str = "adapter",
        clock: Callable[[], datetime] | None = None,
        story: Callable[..., object] | None = None,
    ):
        """``story``: ``meta_surfaces.photo_story_step``, run once the post is confirmed."""
        self._conn, self._client, self._authorize = conn, client, authorize
        self._worker, self._story = worker_id, story
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        init_photo_set_ledger(conn)
        conn.commit()

    def _now(self):
        now = self._clock()
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise PhotoSetAuthorizationError("Photo set clock must be timezone aware")
        return now.astimezone(timezone.utc)

    def _row(self, identifier):
        row = self._conn.execute("SELECT * FROM deliveries WHERE id=?", (identifier,)).fetchone()
        if row is None or row["platform"] != "facebook":
            raise PhotoSetAuthorizationError("A Facebook delivery is required")
        return dict(row)

    def _authorized(self, row, attempt=None) -> AuthorizedPhotoSet:
        try:
            approved = self._authorize(dict(row)) if self._authorize is not None else None
            now = self._now()
            shas = approved.media_sha256s if isinstance(approved, AuthorizedPhotoSet) else ()
            jpegs = approved.jpegs if isinstance(approved, AuthorizedPhotoSet) else ()
            valid = (
                isinstance(approved, AuthorizedPhotoSet)
                and type(approved.delivery_id) is int
                and approved.delivery_id == row["id"]
                and approved.queue_plan_hash == row["plan_hash"]
                and approved.page_id == self._client.account_id
                and isinstance(approved.page_id, str)
                and _ID.fullmatch(approved.page_id)
                and all(
                    isinstance(v, str) and _HEX.fullmatch(v)
                    for v in (approved.plan_sha256, approved.receipt_sha256, approved.nonce)
                )
                and isinstance(shas, tuple)
                and isinstance(jpegs, tuple)
                and 2 <= len(shas) == len(jpegs) <= FEED_POST_MAX_PHOTOS
                and len(set(shas)) == len(shas)
                and all(
                    isinstance(sha, str)
                    and _HEX.fullmatch(sha)
                    and type(data) is bytes
                    and data.startswith(b"\xff\xd8\xff")
                    and data.endswith(b"\xff\xd9")
                    and hashlib.sha256(data).hexdigest() == sha
                    for sha, data in zip(shas, jpegs)
                )
                and isinstance(approved.caption, str)
                and len(approved.caption) <= 4000
                and approved.kind == "PHOTO_SET"
                and approved.timing == "immediate"
                and approved.audience == "public"
                and approved.media_purpose == "publication_master"
                and isinstance(approved.valid_until, datetime)
                and approved.valid_until.utcoffset() is not None
                and now < approved.valid_until <= now + timedelta(minutes=15)
            )
            if valid and attempt is not None:
                recorded = attempt["request"]
                valid = recorded["media_sha256s"] == list(shas) and all(
                    recorded[k] == getattr(approved, k) for k in _BOUND
                )
            if valid:
                return approved
        except Exception:  # noqa: BLE001 -- authority failures never imply permission
            pass
        raise PhotoSetAuthorizationError(
            "Fresh trusted authorization for this exact photo set is required"
        )

    def _still_valid(self, approved):
        if self._now() >= approved.valid_until or self._client.account_id != approved.page_id:
            raise PhotoSetPendingError("Authorization expired or account changed; hold attempt")

    def deliver(self, supplied_row: dict) -> None:
        row = self._row(supplied_row["id"])
        attempt = photo_set_attempt(self._conn, row["id"])
        if attempt is None:
            if row["upload_kind"] is not None or row["status"] != "queued":
                raise PhotoSetAuthorizationError("Delivery cannot start a new photo set")
            approved = self._authorized(row)
            now = self._now()
            if not acquire_lease(
                self._conn,
                row["id"],
                self._worker,
                (now + timedelta(minutes=15)).isoformat(),
                now=now.isoformat(),
            ):
                raise PhotoSetPendingError("Photo set delivery is leased elsewhere")
            if not _begin(
                self._conn,
                row["id"],
                self._worker,
                _request_snapshot(approved),
                self._now().isoformat(),
            ):
                raise PhotoSetAuthorizationError("Photo set checkpoint refused")
            attempt = photo_set_attempt(self._conn, row["id"])
        elif attempt["receipt"] or row["status"] in ("published", STATUS_SET_RECONCILE):
            return self.reconcile(row)
        else:
            if attempt["post_started_at"]:
                raise PhotoSetPendingError("Post write started with no answer; hold attempt")
            if any(not c["photo_id"] for c in attempt["children"].values()):
                raise PhotoSetPendingError("A photo upload started with no answer; hold attempt")
            approved = self._authorized(row, attempt)

        refused, meta = False, NO_STATUS
        try:
            for index, (sha, data) in enumerate(zip(approved.media_sha256s, approved.jpegs)):
                if index in attempt["children"]:
                    continue
                self._still_valid(approved)
                if not _begin_child(self._conn, row["id"], index, sha, self._now().isoformat()):
                    raise PhotoSetPendingError("Photo checkpoint refused; hold attempt")
                alt = alt_for(approved.alt_texts, index, len(approved.jpegs))
                try:
                    receipt = self._client.upload_photo(
                        data,
                        caption="",
                        expected_sha256=sha,
                        published=False,
                        **({"alt_text": alt} if alt else {}),
                    )
                except PhotoUploadUnknownError as exc:
                    refused, meta = is_auth_blocked(exc), status_of(exc)
                    raise PhotoSetPendingError("Photo upload uncertain") from None
                if (
                    not isinstance(receipt, PhotoUploadReceipt)
                    or receipt.page_id != approved.page_id
                    or receipt.sha256 != sha
                    or receipt.published_requested is not False
                    or not _ID.fullmatch(str(receipt.photo_id))
                    or not _retain_child(self._conn, row["id"], index, receipt.photo_id)
                ):
                    raise PhotoSetPendingError("Mismatched photo receipt")
            attempt = photo_set_attempt(self._conn, row["id"])
            ids = [attempt["children"][i]["photo_id"] for i in range(len(approved.jpegs))]
            self._still_valid(approved)
            if not _begin_post(self._conn, row["id"], len(ids), self._now().isoformat()):
                raise PhotoSetPendingError("Post checkpoint refused; hold attempt")
            try:
                post = self._client.create_feed_post(approved.caption, ids)
            except FeedPostUnknownError as exc:
                refused, meta = is_auth_blocked(exc), status_of(exc)
                raise PhotoSetPendingError("Post write uncertain") from None
            if (
                not isinstance(post, FeedPostReceipt)
                or post.page_id != approved.page_id
                or list(post.photo_ids) != ids
                or not _retain_post(self._conn, row["id"], asdict(post) | {"photo_ids": ids})
            ):
                raise PhotoSetPendingError("Mismatched post receipt")
        except PhotoSetPendingError:
            error = (PhotoSetAuthBlockedError if refused else PhotoSetPendingError)(
                "Photo set write uncertain; hold recorded attempt"
            )
            raise with_status(error, meta) from None
        except Exception:  # noqa: BLE001 -- never expose transport details or repeat a POST
            raise PhotoSetPendingError("Photo set write uncertain; hold recorded attempt") from None
        return self.reconcile(row)

    def reconcile(self, supplied_row: dict) -> None:
        """Read-only: confirm the retained post id, never write."""
        refused, meta = False, NO_STATUS
        row = self._row(supplied_row["id"])
        attempt = photo_set_attempt(self._conn, row["id"])
        if row["status"] == "published" and attempt and row["upload_kind"] == PHOTO_SET_KIND:
            return
        if (
            not attempt
            or not attempt["receipt"]
            or row["upload_kind"] != PHOTO_SET_KIND
            or row["status"] != STATUS_SET_RECONCILE
            or row["upload_account"] != self._client.account_id
            or attempt["receipt"]["post_id"] != row["platform_upload_id"]
        ):
            raise PhotoSetPendingError("Post identity unknown or account changed; hold attempt")
        try:
            saved = attempt["receipt"]
            receipt = FeedPostReceipt(
                saved["post_id"],
                saved["page_id"],
                tuple(saved["photo_ids"]),
                saved["requested_version"],
                saved["response_version"],
            )
            status = self._client.read_feed_post(receipt)
        except FeedPostReadbackUnknownError as exc:
            refused, meta = is_auth_blocked(exc), status_of(exc)
        except Exception:  # noqa: BLE001 -- an unknown read cannot authorize a write
            pass
        else:
            if (
                status.post_id == row["platform_upload_id"]
                and status.page_id == row["upload_account"]
                and status.is_published is True
                and _confirm(self._conn, row["id"], status.post_id, status.page_id)
            ):
                story_after_publish(self._story, self._row(row["id"]), attempt["request"])
                return
        error = (PhotoSetAuthBlockedError if refused else PhotoSetPendingError)(
            "Photo set publication unconfirmed; retain identity and read only"
        )
        raise with_status(error, meta)
