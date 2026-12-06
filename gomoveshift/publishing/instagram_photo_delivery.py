"""Authorized Instagram photo or carousel post: one approval, 1-10 photos.

Instagram fetches each photo from a public ``image_url``. Before any container
is made, this delivery downloads every URL and requires its bytes to hash to the
approved photo: a URL that serves anything else holds the delivery, so the post
can only ever carry the approved bytes.

Containers are private and expire on their own, so making them again is safe.
The one public write is ``media_publish``. It is checkpointed before it is sent
and never replayed: a publish that started with no answer is looked for among
the account's newest posts (same caption, published after the checkpoint). One
match is adopted; none or several hold the delivery for a person to look at.
Inject explicitly; no production CLI constructs this consumer.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from ..instagram_hashtags import assert_instagram_hashtags_within_cap
from .instagram_photo_client import (
    CAPTION_LIMIT,
    CAROUSEL_MAX,
    InstagramContainerError,
    InstagramPhotoClient,
    InstagramPublishUnknownError,
    InstagramReadUnknownError,
    is_https_url,
)
from .meta_status import NO_STATUS, status_of, with_status
from .meta_surfaces import story_after_publish
from .photo_alt import alt_for, snapshot_alts
from .queue import PUBLISHED_AT_PLATFORM_RECONCILED, _now_iso, acquire_lease, is_auth_blocked

IG_PHOTO_KIND = "instagram_photo"
IG_CAROUSEL_KIND = "instagram_carousel"
STATUS_IG_STAGING = "awaiting_instagram_photo_publish"
STATUS_IG_RECONCILE = "awaiting_instagram_photo_reconcile"
MAX_IMAGE_BYTES = 8 * 1024 * 1024
CONTAINER_POLLS = 12
CONTAINER_POLL_S = 5
# How long before the checkpoint a found post may be timestamped (clock skew).
FIND_SKEW = timedelta(minutes=2)
_HEX = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[0-9]+")


class InstagramAuthorizationError(Exception):
    """No new write is allowed; authority is missing, stale or mismatched."""


class InstagramPendingError(Exception):
    """Outcome is uncertain or not ready; a started publish is never repeated."""


class InstagramAuthBlockedError(InstagramPendingError):
    """Still held, and the token was refused: the drain pauses Instagram."""

    queue_state = "auth_blocked"


@dataclass(frozen=True, slots=True)
class AuthorizedInstagramPhotos:
    """Result of the trusted port: the signed plan's photos, in order, and the
    public URL of each. The delivery checks every URL's bytes itself."""

    delivery_id: int
    queue_plan_hash: str
    plan_sha256: str
    receipt_sha256: str
    nonce: str
    ig_user_id: str
    caption: str
    media_sha256s: tuple[str, ...]
    image_urls: tuple[str, ...]
    valid_until: datetime
    kind: str
    timing: str
    audience: str
    media_purpose: str
    #: Alt text per photo, in order ("" for none); None from a port that has none.
    alt_texts: tuple[str, ...] | list[str] | None = None


def init_instagram_photo_ledger(conn) -> None:
    """Explicit additive initialization; preserve any caller transaction."""
    conn.execute("SAVEPOINT instagram_photo_schema")
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS instagram_photo_attempts (
            delivery_id INTEGER PRIMARY KEY, plan_sha256 TEXT NOT NULL UNIQUE,
            request_json TEXT NOT NULL, started_at TEXT NOT NULL,
            container_id TEXT, publish_started_at TEXT, media_id TEXT
        )""")
    except BaseException:
        conn.execute("ROLLBACK TO instagram_photo_schema")
        conn.execute("RELEASE instagram_photo_schema")
        raise
    conn.execute("RELEASE instagram_photo_schema")


def instagram_photo_attempt(conn, delivery_id: int) -> dict | None:
    row = conn.execute(
        "SELECT * FROM instagram_photo_attempts WHERE delivery_id=?", (delivery_id,)
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["request"] = json.loads(result.pop("request_json"))
    return result


def fetch_image(url: str) -> bytes:
    """Download one public image the way Instagram will: no redirects, size-capped.
    With a named agent (``site_http``): the site answers HTTP 403 to Python's default ones."""
    import requests

    from ..site_http import site_headers

    session = requests.Session()
    session.trust_env = False
    with session.get(
        url, allow_redirects=False, timeout=(10, 30), stream=True, headers=site_headers()
    ) as response:
        if response.status_code != 200:
            raise ValueError("image URL did not answer 200")
        if not response.headers.get("content-type", "").startswith("image/jpeg"):
            raise ValueError("image URL is not a JPEG")
        chunks, size = [], 0
        for chunk in response.iter_content(1024 * 1024):
            size += len(chunk)
            if size > MAX_IMAGE_BYTES:
                raise ValueError("image URL serves more than 8 MB")
            chunks.append(chunk)
    return b"".join(chunks)


def _kind_for(count: int) -> str:
    return IG_PHOTO_KIND if count == 1 else IG_CAROUSEL_KIND


def _begin(conn, delivery_id, owner, request, now) -> bool:
    if conn.in_transaction:
        raise ValueError("Instagram checkpoint requires its own transaction")
    if request["delivery_id"] != delivery_id or request["valid_until"] <= now:
        return False
    with conn:
        changed = conn.execute(
            "UPDATE deliveries SET status=?, upload_kind=?, upload_account=?, updated_at=? "
            "WHERE id=? AND platform='instagram' AND status='queued' AND shadow=0 "
            "AND plan_hash=? AND lease_owner=? AND lease_expires_at>? "
            "AND (scheduled_at IS NULL OR scheduled_at<=?) "
            "AND (next_attempt_at IS NULL OR next_attempt_at<=?) "
            "AND platform NOT IN (SELECT platform FROM platform_pauses) "
            "AND upload_kind IS NULL AND upload_account IS NULL "
            "AND platform_upload_id IS NULL AND platform_post_id IS NULL",
            (
                STATUS_IG_STAGING,
                _kind_for(len(request["media_sha256s"])),
                request["ig_user_id"],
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
            "INSERT INTO instagram_photo_attempts "
            "(delivery_id,plan_sha256,request_json,started_at) VALUES (?,?,?,?)",
            (
                delivery_id,
                request["plan_sha256"],
                json.dumps(request, sort_keys=True, separators=(",", ":")),
                now,
            ),
        )
    return True


def _begin_publish(conn, delivery_id, container_id, now) -> bool:
    with conn:
        return (
            conn.execute(
                "UPDATE instagram_photo_attempts SET container_id=?, publish_started_at=? "
                "WHERE delivery_id=? AND publish_started_at IS NULL AND media_id IS NULL "
                "AND EXISTS (SELECT 1 FROM deliveries d WHERE d.id=? AND d.status=?)",
                (container_id, now, delivery_id, delivery_id, STATUS_IG_STAGING),
            ).rowcount
            == 1
        )


def _retain(conn, delivery_id, account, media_id) -> bool:
    with conn:
        changed = conn.execute(
            "UPDATE deliveries SET status=?, platform_upload_id=?, updated_at=? "
            "WHERE id=? AND status=? AND upload_account=? "
            "AND platform_upload_id IS NULL AND platform_post_id IS NULL",
            (STATUS_IG_RECONCILE, media_id, _now_iso(), delivery_id, STATUS_IG_STAGING, account),
        ).rowcount
        if changed != 1:
            return False
        if (
            conn.execute(
                "UPDATE instagram_photo_attempts SET media_id=? "
                "WHERE delivery_id=? AND media_id IS NULL AND publish_started_at IS NOT NULL",
                (media_id, delivery_id),
            ).rowcount
            != 1
        ):
            raise ValueError("Instagram receipt checkpoint conflict")
    return True


def _confirm(conn, delivery_id, media_id, account, permalink) -> bool:
    now = _now_iso()
    with conn:
        return (
            conn.execute(
                "UPDATE deliveries SET status='published', platform_post_id=?, "
                "destination_account=?, published_at=?, published_at_source=?, "
                "updated_at=?, error_class=NULL, error_detail=NULL, lease_owner=NULL, "
                "lease_expires_at=NULL, next_attempt_at=NULL, next_attempt_reason=NULL "
                "WHERE id=? AND status=? AND upload_account=? AND platform_upload_id=? "
                "AND EXISTS (SELECT 1 FROM instagram_photo_attempts "
                "WHERE delivery_id=deliveries.id AND media_id=?)",
                (
                    permalink,
                    account,
                    now,
                    PUBLISHED_AT_PLATFORM_RECONCILED,
                    now,
                    delivery_id,
                    STATUS_IG_RECONCILE,
                    account,
                    media_id,
                    media_id,
                ),
            ).rowcount
            == 1
        )


def _request_snapshot(approved: AuthorizedInstagramPhotos) -> dict:
    snapshot = snapshot_alts(asdict(approved))
    snapshot["media_sha256s"] = list(approved.media_sha256s)
    snapshot["image_urls"] = list(approved.image_urls)
    snapshot["valid_until"] = approved.valid_until.astimezone(timezone.utc).isoformat()
    return snapshot


_BOUND = ("queue_plan_hash", "plan_sha256", "receipt_sha256", "nonce", "ig_user_id", "caption")


class InstagramPhotoDelivery:
    def __init__(
        self,
        conn,
        client: InstagramPhotoClient,
        *,
        authorize: Callable[[dict], AuthorizedInstagramPhotos] | None = None,
        fetch: Callable[[str], bytes] = fetch_image,
        worker_id: str = "adapter",
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        story: Callable[..., object] | None = None,
    ):
        """``story``: ``meta_surfaces.photo_story_step``, run once the post is confirmed."""
        self._conn, self._client, self._authorize = conn, client, authorize
        self._story = story
        self._fetch, self._sleep, self._worker = fetch, sleep, worker_id
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        init_instagram_photo_ledger(conn)
        conn.commit()

    def _now(self):
        now = self._clock()
        if not isinstance(now, datetime) or now.utcoffset() is None:
            raise InstagramAuthorizationError("Instagram clock must be timezone aware")
        return now.astimezone(timezone.utc)

    def _row(self, identifier):
        row = self._conn.execute("SELECT * FROM deliveries WHERE id=?", (identifier,)).fetchone()
        if row is None or row["platform"] != "instagram":
            raise InstagramAuthorizationError("An Instagram delivery is required")
        return dict(row)

    def _authorized(self, row, attempt=None) -> AuthorizedInstagramPhotos:
        try:
            approved = self._authorize(dict(row)) if self._authorize is not None else None
            now = self._now()
            ok = isinstance(approved, AuthorizedInstagramPhotos)
            shas = approved.media_sha256s if ok else ()
            urls = approved.image_urls if ok else ()
            valid = (
                ok
                and type(approved.delivery_id) is int
                and approved.delivery_id == row["id"]
                and approved.queue_plan_hash == row["plan_hash"]
                and approved.ig_user_id == self._client.account_id
                and isinstance(approved.ig_user_id, str)
                and _ID.fullmatch(approved.ig_user_id)
                and all(
                    isinstance(v, str) and _HEX.fullmatch(v)
                    for v in (approved.plan_sha256, approved.receipt_sha256, approved.nonce)
                )
                and isinstance(shas, tuple)
                and isinstance(urls, tuple)
                and 1 <= len(shas) == len(urls) <= CAROUSEL_MAX
                and len(set(shas)) == len(shas)
                and all(isinstance(s, str) and _HEX.fullmatch(s) for s in shas)
                and all(is_https_url(u) for u in urls)
                and isinstance(approved.caption, str)
                and len(approved.caption) <= CAPTION_LIMIT
                and approved.kind == ("PHOTO" if len(shas) == 1 else "PHOTO_SET")
                and approved.timing == "immediate"
                and approved.audience == "public"
                and approved.media_purpose == "publication_master"
                and isinstance(approved.valid_until, datetime)
                and approved.valid_until.utcoffset() is not None
                and now < approved.valid_until <= now + timedelta(minutes=15)
            )
            if valid and attempt is not None:
                recorded = attempt["request"]
                valid = (
                    recorded["media_sha256s"] == list(shas)
                    and recorded["image_urls"] == list(urls)
                    and all(recorded[k] == getattr(approved, k) for k in _BOUND)
                )
            if valid:
                return approved
        except Exception:  # noqa: BLE001 -- authority failures never imply permission
            pass
        raise InstagramAuthorizationError(
            "Fresh trusted authorization for these exact Instagram photos is required"
        )

    def _still_valid(self, approved):
        if self._now() >= approved.valid_until or self._client.account_id != approved.ig_user_id:
            raise InstagramPendingError("Authorization expired or account changed; hold attempt")

    def _check_urls(self, approved):
        for sha, url in zip(approved.media_sha256s, approved.image_urls):
            try:
                data = self._fetch(url)
            except Exception:  # noqa: BLE001
                raise InstagramPendingError("A photo URL could not be read; hold") from None
            if not (
                type(data) is bytes
                and data.startswith(b"\xff\xd8\xff")
                and hashlib.sha256(data).hexdigest() == sha
            ):
                raise InstagramPendingError("A photo URL does not serve the approved photo")

    def _container(self, approved) -> str:
        n = len(approved.image_urls)

        def alt(i):  # left out entirely when empty, so the old call shape stays
            text = alt_for(approved.alt_texts, i, n)
            return {"alt_text": text} if text else {}

        if n == 1:
            container = self._client.create_photo_container(
                approved.image_urls[0], approved.caption, **alt(0)
            )
        else:
            children = [
                self._client.create_carousel_item(u, **alt(i))
                for i, u in enumerate(approved.image_urls)
            ]
            for child in children:
                self._wait(child)
            container = self._client.create_carousel(children, approved.caption)
        self._wait(container)
        return container

    def _wait(self, container):
        for _ in range(CONTAINER_POLLS):
            status = self._client.container_status(container)
            if status == "FINISHED":
                return
            if status != "IN_PROGRESS":
                raise InstagramPendingError("Instagram refused a photo container")
            self._sleep(CONTAINER_POLL_S)
        raise InstagramPendingError("Instagram photo container not ready yet")

    def deliver(self, supplied_row: dict) -> None:
        row = self._row(supplied_row["id"])
        attempt = instagram_photo_attempt(self._conn, row["id"])
        if attempt is None:
            if row["upload_kind"] is not None or row["status"] != "queued":
                raise InstagramAuthorizationError("Delivery cannot start a new Instagram post")
            approved = self._authorized(row)
            # Refused before any lease or checkpoint, never trimmed (the
            # builders trim): an over-cap caption never reaches Instagram.
            assert_instagram_hashtags_within_cap(
                approved.caption, where=f"instagram photo delivery {row['id']}"
            )
            now = self._now()
            if not acquire_lease(
                self._conn,
                row["id"],
                self._worker,
                (now + timedelta(minutes=15)).isoformat(),
                now=now.isoformat(),
            ):
                raise InstagramPendingError("Instagram delivery is leased elsewhere")
            if not _begin(
                self._conn,
                row["id"],
                self._worker,
                _request_snapshot(approved),
                self._now().isoformat(),
            ):
                raise InstagramAuthorizationError("Instagram checkpoint refused")
        elif (
            attempt["media_id"]
            or attempt["publish_started_at"]
            or row["status"] != STATUS_IG_STAGING
        ):
            return self.reconcile(row)
        else:
            approved = self._authorized(row, attempt)

        refused, meta = False, NO_STATUS
        try:
            self._check_urls(approved)
            container = self._container(approved)
            if not self._client.quota_left():
                raise InstagramPendingError("Instagram publishing limit reached; hold")
            self._still_valid(approved)
            if not _begin_publish(self._conn, row["id"], container, self._now().isoformat()):
                raise InstagramPendingError("Publish checkpoint refused; hold attempt")
            try:
                media = self._client.publish(container)
            except InstagramPublishUnknownError as exc:
                refused, meta = is_auth_blocked(exc), status_of(exc)
                raise InstagramPendingError("Instagram publish uncertain") from None
            if not _retain(self._conn, row["id"], approved.ig_user_id, media):
                raise InstagramPendingError("Mismatched publish receipt")
        except InstagramContainerError as exc:
            # Nothing is public yet; a later run makes new containers.
            error = (InstagramAuthBlockedError if is_auth_blocked(exc) else InstagramPendingError)(
                "Instagram container not ready; nothing published"
            )
            raise with_status(error, status_of(exc)) from None
        except InstagramPendingError:
            error = (InstagramAuthBlockedError if refused else InstagramPendingError)(
                "Instagram post not confirmed; hold recorded attempt"
            )
            raise with_status(error, meta) from None
        except Exception:  # noqa: BLE001 -- never expose transport details or repeat a publish
            raise InstagramPendingError("Instagram post uncertain; hold recorded attempt") from None
        return self.reconcile(self._row(row["id"]))

    def _find_lost(self, row, attempt):
        """A publish with no answer: adopt exactly one new post with the same caption."""
        started = datetime.fromisoformat(attempt["publish_started_at"])
        caption = attempt["request"]["caption"]
        found = [
            m
            for m in self._client.recent_media()
            if m.caption == caption
            and datetime.fromisoformat(m.timestamp.replace("+0000", "+00:00"))
            >= started - FIND_SKEW
        ]
        if len(found) != 1 or not _retain(
            self._conn, row["id"], row["upload_account"], found[0].media_id
        ):
            raise InstagramPendingError("Lost Instagram publish not found exactly once")

    def reconcile(self, supplied_row: dict) -> None:
        """Read-only: confirm the retained media id, or find a lost publish. Never writes."""
        refused, meta = False, NO_STATUS
        row = self._row(supplied_row["id"])
        attempt = instagram_photo_attempt(self._conn, row["id"])
        if row["status"] == "published" and attempt and attempt["media_id"]:
            return
        if (
            not attempt
            or not attempt["publish_started_at"]
            or row["upload_account"] != self._client.account_id
        ):
            raise InstagramPendingError("Instagram post identity unknown; hold attempt")
        try:
            if not attempt["media_id"]:
                self._find_lost(row, attempt)
                row = self._row(row["id"])
                attempt = instagram_photo_attempt(self._conn, row["id"])
            if (
                row["status"] != STATUS_IG_RECONCILE
                or attempt["media_id"] != row["platform_upload_id"]
            ):
                raise InstagramPendingError("Instagram post identity mismatch")
            media = self._client.read_media(attempt["media_id"])
        except InstagramReadUnknownError as exc:
            refused, meta = is_auth_blocked(exc), status_of(exc)
        except Exception:  # noqa: BLE001 -- an unknown read cannot authorize a write
            pass
        else:
            if (
                media.media_id == row["platform_upload_id"]
                and media.account_id == row["upload_account"]
                and media.caption == attempt["request"]["caption"]
                and _confirm(
                    self._conn, row["id"], media.media_id, media.account_id, media.permalink
                )
            ):
                story_after_publish(
                    self._story, self._row(row["id"]), attempt["request"], media.media_id
                )
                return
        error = (InstagramAuthBlockedError if refused else InstagramPendingError)(
            "Instagram publication unconfirmed; retain identity and read only"
        )
        raise with_status(error, meta)
