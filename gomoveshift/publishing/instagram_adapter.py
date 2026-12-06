"""Instagram Reels publishing adapter (Graph API). Resumable local-file
upload to ``rupload.facebook.com`` — no public Drive URL in the path.
The publishing-limit quota is read live via ``content_publishing_limit``
immediately before every ``media_publish`` call — never cached, see
``docs/social-publishing-meta.md``."""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional, Tuple
from urllib.parse import urlsplit

import requests

from gomoveshift.instagram_hashtags import (
    InstagramHashtagCapError,
    assert_instagram_hashtags_within_cap,
)
from gomoveshift.publishing.first_comment import (
    delete_graph_comment,
    post_graph_comment,
    read_graph_comment,
    replace_graph_comment,
)
from gomoveshift.publishing.instagram_reels_spec import ReelsSpecError, make_in_spec_bytes
from gomoveshift.publishing.meta_auth import graph_error_tag
from gomoveshift.publishing.meta_graph import (
    GRAPH_TIMEOUT,
    META_THROTTLE_CODES,
    graph_base_url,
    graph_post,
    raise_graph_error,
)
from gomoveshift.publishing.models import InstagramPayload, ShortPublishRecord
from gomoveshift.publishing.queue import PUBLISHED_AT_PLATFORM_CONFIRMED as PLATFORM_CONFIRMED
from gomoveshift.publishing.queue import (
    acquire_lease,
    find_delivery,
    restart_delivery,
    transition,
)

logger = logging.getLogger(__name__)

#: Exact-host allowlist for any upload URL, checked before any bytes are sent.
ALLOWED_UPLOAD_HOSTS = frozenset({"rupload.facebook.com", "graph.facebook.com"})
#: Containers expire 24h after creation — never publish one staged earlier.
CONTAINER_EXPIRY = timedelta(hours=24)
_AUTH_ERROR_CODES = frozenset({190})
_AUTH_ERROR_SUBCODES = frozenset({458, 459, 460, 463, 467})
_RATE_LIMIT_CODES = META_THROTTLE_CODES
#: "The media is not ready for publishing, please wait" (HTTP 400, code 9007,
#: subcode 2207027): the container is still processing, so it is retryable.
_MEDIA_NOT_READY = (9007, 2207027)
#: How often, and for how long at most, to poll a container's ``status_code``
#: for FINISHED before ``media_publish``. The bound sits well inside
#: ``LEASE_SEC``; a container still processing at the bound is retried later.
CONTAINER_READY_POLL_S = 10
CONTAINER_READY_TIMEOUT_S = 300
#: A failed byte upload leaves a container that reads IN_PROGRESS exactly like
#: one never sent any bytes, until it expires 24 h later; it is abandoned and
#: never published. So a failed upload starts over on a fresh container, this
#: many tries in all, waiting ``UPLOAD_RETRY_BACKOFF_S`` times the try number
#: between them. 2026-11-14: 15 of 19 rows since 10-31 failed one rupload POST
#: and went permanent.
UPLOAD_ATTEMPTS = 3
#: Most media a duplicate scan reads while paging back to a row's creation. A scan that
#: stops here without reaching back is still refused (``ig_media_scan``).
MEDIA_SCAN_CAP = 500
#: rupload's answer when Meta's own processing after the last byte runs past
#: its ~33 s limit (2026-11-30: passes came back at ~22 s, failures at ~33 s,
#: for the same file minutes apart, 13.7-92 MB alike). Not caused by the file,
#: so a pass whose every try hits it is retried on a later pass.
_RUPLOAD_PROCESSING_TIMEOUT = "type=ProcessingFailedError "
#: After that timeout Meta keeps processing: in the 2026-11-30 probe (reel 404's
#: 78 MB file, unpublished containers) the same container read FINISHED within
#: seconds, with or without a second POST into it. So the container is kept and
#: its status polled this long; still processing, the same bytes go to the same
#: container once more and it is polled this long again. Only then does the try
#: start over on a fresh container. Nothing is published until FINISHED.
PFE_RESCUE_WAIT_S = 60
UPLOAD_RETRY_BACKOFF_S = 30
#: rupload's ``debug_info.message`` is response data: one line, this long at most.
_RUPLOAD_MESSAGE_MAX = 300
_RUPLOAD_TYPE_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]")


def _media_time(media: dict) -> Optional[datetime]:
    from .ig_media_scan import parse_ts

    return parse_ts(media.get("timestamp"))


class InstagramPublishError(Exception):  # queue_state names the queue.py state this maps to
    queue_state: str = "failed_permanent"


class InstagramAuthBlockedError(InstagramPublishError):
    queue_state = "auth_blocked"


class InstagramRetryableError(InstagramPublishError):
    queue_state = "retry_wait"


class InstagramPublishingLimitError(InstagramRetryableError):
    """Publishing-limit refusal — the rolling 24h window self-heals, so this
    is retryable, never permanent. Raised both when the account is at/over
    quota and when the quota reading itself is malformed/missing (fail
    closed rather than assume quota is fine)."""

    throttle = True


class InstagramRateLimitedError(InstagramRetryableError):
    """Meta's rate limit (``meta_graph.META_THROTTLE_CODES``): the app or account
    must wait; the post is fine. The handler turns it into a throttle that charges
    no attempt. ``retry_after_s``, when set, is Meta's own wait (``meta_graph.throttle_wait``)."""

    throttle = True


class InstagramContainerPendingError(InstagramRetryableError):
    """The container is still processing at the end of the poll. Kept on the
    row and polled again next pass, outside ``max_attempts`` (the handler maps
    it to ``dispatch.ReconcilePendingError``): it can still turn ``FINISHED``,
    and it expires on its own at 24 h, when the row starts over. Never answered
    with a fresh container while it is ``IN_PROGRESS``: see ``_publish``."""


class InstagramPermanentError(InstagramPublishError):  # message names the recovery action
    queue_state = "failed_permanent"


class InstagramUploadError(InstagramPermanentError):
    """The byte upload to ``rupload.facebook.com`` failed. Permanent for the
    container it targeted; the shorts adapter retries on a fresh one."""


class InstagramUploadTimeoutError(InstagramRetryableError):
    """Every try this pass hit rupload ``ProcessingFailedError``: Meta's own
    processing timed out, not a fault in the file. Counted against
    ``max_attempts`` like any retry; the row was let go of its abandoned
    container first, so the next pass uploads to fresh ones."""


class UnsafeUploadHostError(InstagramPermanentError):  # upload URL failed the host allowlist
    pass


class InstagramHashtagCapRefusedError(InstagramPermanentError):
    """The caption (or comment) carries more hashtags than Instagram takes
    (``INSTAGRAM_MAX_HASHTAGS``). Nothing was sent: rebuild the text."""


def _refuse_over_hashtag_cap(text: str, where: str) -> None:
    """The last gate before Instagram text leaves: refuse, never trim."""
    try:
        assert_instagram_hashtags_within_cap(text, where=where)
    except InstagramHashtagCapError as exc:
        raise InstagramHashtagCapRefusedError(str(exc)) from exc


@dataclass(frozen=True, slots=True)
class ContainerHandle:
    container_id: str
    upload_url: str
    created_at: datetime

    def is_expired(self, now: datetime | None = None) -> bool:
        return (now or datetime.now(timezone.utc)) - self.created_at >= CONTAINER_EXPIRY


_BODY_EXCERPT_MAX = 300
_TOKENISH = re.compile(
    r"(?i)(access_token[\"']?\s*[=:]\s*[\"']?)[^\s&\"',}]+|((?:bearer|oauth)\s+)\S+"
)


def _body_excerpt(raw_text: object, secrets: tuple[str, ...]) -> str:
    """Bounded, whitespace-collapsed, token-redacted excerpt of a raw
    response body; empty when there is none."""
    if not isinstance(raw_text, str):
        return ""
    text = raw_text
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    text = _TOKENISH.sub(lambda m: f"{m.group(1) or m.group(2)}[redacted]", text)
    return " ".join(text.split())[:_BODY_EXCERPT_MAX]


def _raise_for_graph_error(
    status_code: int,
    body: dict,
    op: str | None = None,
    raw_text: object = None,
    secrets: tuple[str, ...] = (),
) -> None:
    """Classify a Graph API error. Never includes the token — only the
    platform's own error body fields. With no ``error`` object the raw body
    (bounded, token-redacted) stands in for the missing message, and ``op``
    names the request in the tag. Neither changes the classification."""
    error = (body or {}).get("error") or {}
    code, subcode = error.get("code"), error.get("error_subcode")
    message = str(error.get("message") or "unknown Graph API error")
    if not error:
        excerpt = _body_excerpt(raw_text, secrets)
        if excerpt:
            message = f"{message} (response body: {excerpt})"
    tag = graph_error_tag(status_code, error, op)
    if code in _AUTH_ERROR_CODES or subcode in _AUTH_ERROR_SUBCODES:
        raise InstagramAuthBlockedError(f"{tag} Meta access token expired or revoked; reauthorize")
    if (code, subcode) == _MEDIA_NOT_READY:
        raise InstagramRetryableError(f"{tag} media container not ready for publishing: {message}")
    if code in _RATE_LIMIT_CODES:
        raise InstagramRateLimitedError(f"{tag} Meta rate limit: {message}")
    if status_code >= 500:
        raise InstagramRetryableError(f"{tag} transient Graph API error: {message}")
    raise InstagramPermanentError(
        f"{tag} Graph API permanently rejected the request: {message} — not "
        "automatically retryable; this can mean a content/account rejection "
        "or a request bug (e.g. an invalid/nonexistent field), verify before "
        "resubmitting"
    )


def _raise_for_rupload_error(status_code: int, body: dict) -> None:
    """Classify a failed byte upload. rupload answers with ``debug_info``
    (``type``, ``message``, ``retriable``), never a Graph ``error`` object,
    so the Graph classifier read every one as "unknown Graph API error"."""
    info = (body or {}).get("debug_info") or {}
    kind = _RUPLOAD_TYPE_UNSAFE.sub("", str(info.get("type") or ""))[:64] or "-"
    retriable = info.get("retriable")
    message = " ".join(str(info.get("message") or "no debug_info message").split())
    raise InstagramUploadError(
        f"[rupload http={status_code} type={kind} "
        f"retriable={'-' if retriable is None else retriable}] "
        f"video upload failed: {message[:_RUPLOAD_MESSAGE_MAX]} — this container is "
        "abandoned and never published; a fresh container is the retry"
    )


class InstagramReelsAdapter:
    """Publishes a single Reel via the Instagram Graph API."""

    def __init__(self, credentials, session=None, graph_version=None):
        self._ig_user_id = credentials["ig_user_id"]
        self._access_token = credentials["page_access_token"]
        graph_version = graph_version or credentials.get("graph_version")
        self._base = graph_base_url(graph_version)
        self._session = session or requests.Session()

    @property
    def account_id(self) -> str:
        """The IG user every request from this client is addressed to. Public
        because the delivery receipt records WHERE a post landed and
        this is the only object that knows."""
        return self._ig_user_id

    @property
    def _auth_headers(self) -> dict:
        """The token as a header: ``requests`` puts GET ``params`` into the
        URL, which a ConnectionError message then echoes."""
        return {"Authorization": f"OAuth {self._access_token}"}

    def _request(self, method: str, url: str, op: str | None, **kwargs) -> dict:
        """``graph_post``/``graph_get`` with the raw body and the request's
        name kept for the error: the shared helper decodes to ``{}`` on a
        non-JSON body and the hook never sees the text."""
        kwargs.setdefault("timeout", GRAPH_TIMEOUT)
        response = getattr(self._session, method)(url, **kwargs)
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code >= 400 or (body or {}).get("error"):
            raw = getattr(response, "text", None)
            if not isinstance(raw, str) and body:
                raw = json.dumps(body, default=str)
            raise_graph_error(
                response, body, _raise_for_graph_error,
                op=op, raw_text=raw, secrets=(self._access_token,),
            )  # fmt: skip
        return body

    def _post(self, url: str, op: str | None = None, **kwargs) -> dict:
        return self._request("post", url, op, **kwargs)

    def _get(self, url: str, op: str | None = None, **kwargs) -> dict:
        return self._request("get", url, op, **kwargs)

    def post_comment(self, object_id: str, text: str, also_accept: Iterable[str] = ()) -> str:
        """Post a top-level comment on ``object_id`` (first-comment drain).
        A permission-class error raises ``CommentPermissionError`` naming
        ``instagram_manage_comments``. ``also_accept`` is the texts a relink replaced: one already
        live raises ``first_comment.PriorCommentLiveError`` and nothing is posted.
        A comment over Instagram's hashtag cap is refused before anything is sent."""
        _refuse_over_hashtag_cap(text, f"instagram comment on {object_id}")
        return post_graph_comment(
            self._session,
            self._base,
            object_id,
            text,
            self._access_token,
            text_field="text",
            permission="instagram_manage_comments",
            raise_for_error=_raise_for_graph_error,
            also_accept=also_accept,
            own_id=self._ig_user_id,
            post_beside_foreign=True,
            report_duplicates=True,
        )

    def edit_comment(self, comment_id: str, text: str, object_id: str | None = None) -> str | None:
        """Instagram cannot edit a comment's text (the IG Comment node only hides/unhides): delete
        ``comment_id`` on ``object_id``, then post ``text`` once the delete is confirmed. Returns
        the id of the comment that now says ``text``."""
        if not object_id:
            raise InstagramPermanentError(f"cannot replace comment {comment_id}: media id unknown")
        _refuse_over_hashtag_cap(text, f"instagram comment on {object_id}")
        return replace_graph_comment(
            self._session, self._base, object_id, comment_id, text, self._access_token,
            text_field="text", permission="instagram_manage_comments",
            raise_for_error=_raise_for_graph_error, own_id=self._ig_user_id,
        )  # fmt: skip

    def read_comment(self, comment_id: str, object_id: str | None = None) -> str | None:
        """The text comment ``comment_id`` says now (``.author`` is who wrote it), or ``None``
        when Graph says it is gone (confirmed by listing ``object_id`` when given)."""
        return read_graph_comment(
            self._session, self._base, comment_id, self._access_token,
            text_field="text", permission="instagram_manage_comments",
            raise_for_error=_raise_for_graph_error, object_id=object_id,
        )  # fmt: skip

    def own_id(self) -> str:
        """Our own account id: what a comment's author must be for it to be ours."""
        return self._ig_user_id

    def delete_comment(self, comment_id: str, object_id: str | None = None) -> None:
        """Delete the account's own comment (``DELETE /{comment-id}``)."""
        delete_graph_comment(
            self._session, self._base, comment_id, self._access_token,
            text_field="text", permission="instagram_manage_comments", raise_for_error=_raise_for_graph_error,
            object_id=object_id,
        )  # fmt: skip

    def _check_publishing_limit(self) -> None:
        """Live read of the account's rolling publishing-limit quota
        — called fresh before every
        ``media_publish``, never cached between publishes."""
        body = self._get(
            f"{self._base}/{self._ig_user_id}/content_publishing_limit",
            op="check_publishing_limit",
            params={"fields": "quota_usage,config"},
            headers=self._auth_headers,
        )
        entries = body.get("data") or []
        if not entries:
            raise InstagramPublishingLimitError(
                "Instagram publishing-limit check returned no data — "
                "refusing to publish without a confirmed quota reading"
            )
        entry = entries[0]
        config = entry.get("config") or {}
        quota_usage, quota_total = entry.get("quota_usage"), config.get("quota_total")
        if quota_usage is None or quota_total is None:
            raise InstagramPublishingLimitError(
                "Instagram publishing-limit response is missing quota_usage/quota_total — "
                "refusing to publish without a confirmed quota reading"
            )
        if quota_usage >= quota_total:
            window_hours = config.get("quota_duration", 86400) / 3600
            raise InstagramPublishingLimitError(
                f"Instagram publishing limit reached: {quota_usage}/{quota_total} used "
                f"in the rolling {window_hours:.0f}h window (0 remaining) — "
                "retry once the window advances"
            )

    def create_container(self, payload: InstagramPayload) -> ContainerHandle:
        _refuse_over_hashtag_cap(payload.caption, "instagram reel caption")
        body = self._post(
            f"{self._base}/{self._ig_user_id}/media",
            op="create_container",
            data={
                "media_type": "REELS",
                "caption": payload.caption,
                "upload_type": "resumable",
                "access_token": self._access_token,
            },
        )
        return ContainerHandle(body["id"], body["uri"], datetime.now(timezone.utc))

    def upload_video(self, upload_url: str, video_bytes: bytes) -> None:
        parsed = urlsplit(upload_url)
        if parsed.scheme != "https" or parsed.hostname not in ALLOWED_UPLOAD_HOSTS:
            raise UnsafeUploadHostError(
                f"refusing upload to {parsed.scheme}://{parsed.hostname}: not an allowlisted host"
            )
        # A transfer that breaks off (write or read timeout, reset) is an
        # upload failure like a rupload error reply: ``_create_and_upload``
        # then starts over on a fresh container. Raised raw, it skipped that
        # retry and left the bare container IN_PROGRESS until the row ran
        # out of attempts (Day 10 reel, 2026-11-26).
        try:
            graph_post(
                self._session,
                upload_url,
                _raise_for_rupload_error,
                headers={
                    "Authorization": f"OAuth {self._access_token}",
                    "offset": "0",
                    "file_size": str(len(video_bytes)),
                },
                data=video_bytes,
            )
        except requests.RequestException as exc:
            detail = " ".join(str(exc).split())[:300]
            raise InstagramUploadError(
                f"[rupload transport={type(exc).__name__}] {detail}"
            ) from exc

    def _fetch_permalink(self, media_id: str) -> Optional[str]:
        """Best-effort permalink lookup on a published media object.

        A *container* has no ``permalink`` field — Graph rejects a request
        for it with (#100) "Tried accessing nonexisting field (permalink)",
        which ``_raise_for_graph_error`` maps to ``InstagramPermanentError``.
        Only the published *media* object supports ``permalink``, so this is
        always a separate GET, never read off a container or off
        ``media_publish``'s own response. Any failure here — including a
        request that itself errors — is swallowed: the permalink is
        presentation-only and must never turn an otherwise-successful
        publish/reconciliation into a reported failure.

        ``requests`` errors are caught alongside ``InstagramPublishError``:
        ``_get`` does NOT wrap the underlying ``self._session.get`` call, so
        a connection reset or read timeout on this presentation-only lookup
        would otherwise propagate and fail a publish that already
        succeeded."""
        try:
            body = self._get(
                f"{self._base}/{media_id}",
                op="fetch_permalink",
                params={"fields": "permalink"},
                headers=self._auth_headers,
            )
        except (InstagramPublishError, requests.RequestException):
            return None
        return body.get("permalink")

    def publish_container(self, container: ContainerHandle) -> dict:
        if container.is_expired():
            raise InstagramPermanentError(
                "media container expired (>24h since creation) — "
                "recreate the container and re-upload; can't be revived"
            )
        self._check_publishing_limit()
        body = self._post(
            f"{self._base}/{self._ig_user_id}/media_publish",
            op="publish_container",
            data={"creation_id": container.container_id, "access_token": self._access_token},
        )
        media_id = body.get("id")
        # NOTE: `media_publish`'s own response does not carry `permalink` —
        # any value read off it here would be silently always None. The
        # permalink is fetched separately, on the published media id.
        permalink = self._fetch_permalink(media_id) if media_id else None
        return {"media_id": media_id, "permalink": permalink}

    def check_publishing_limit(self) -> None:
        """The live publishing-limit read alone, for a caller that checkpoints
        between it and ``media_publish`` (``instagram_reel_delivery``): raises
        ``InstagramPublishingLimitError`` when none is left, before anything is sent."""
        self._check_publishing_limit()

    def publish_media(self, container_id: str) -> str:
        """``media_publish`` alone, once the caller read the limit
        (:meth:`check_publishing_limit`) and checkpointed this one public write.
        Returns the new media id; reads nothing after it."""
        body = self._post(
            f"{self._base}/{self._ig_user_id}/media_publish",
            op="publish_container",
            data={"creation_id": container_id, "access_token": self._access_token},
        )
        media_id = body.get("id")
        if not media_id:
            raise InstagramRetryableError("media_publish answered without a media id")
        return str(media_id)

    def list_recent_media(
        self,
        limit: int = 50,
        *,
        until: Optional[datetime] = None,
        cap: Optional[int] = None,
    ) -> list:
        """Read-only: the account's most recent media (newest first), for the
        remote duplicate scan in ``queue recover-terminal`` and
        ``reconcile_awaiting_ig``. Publishes nothing.

        One page of ``limit``. With ``until``, follows Graph's ``paging.cursors.after``
        until the oldest media read is at or before ``until``, the account runs out, or
        ``cap`` media are read. ``listing_complete`` then says whether the account ran
        out: a scan that stopped at the cap is not the whole account."""
        cap = cap or MEDIA_SCAN_CAP
        out: list = []
        after: Optional[str] = None
        self.listing_complete = False
        while True:
            params = {
                "fields": "id,caption,permalink,timestamp,media_product_type",
                "limit": limit,
            }
            if after:
                params["after"] = after
            body = self._get(
                f"{self._base}/{self._ig_user_id}/media",
                op="list_recent_media",
                params=params,
                headers=self._auth_headers,
            )
            page = list(body.get("data") or [])
            out.extend(page)
            after = ((body.get("paging") or {}).get("cursors") or {}).get("after")
            has_next = bool((body.get("paging") or {}).get("next")) and bool(after)
            if not has_next:
                self.listing_complete = True
                break
            if until is None:
                break
            stamps = [_media_time(m) for m in page]
            if any(t is None for t in stamps) or not page:
                break  # an unreadable stamp: stop; the reach-back check refuses it
            if min(stamps) <= until or len(out) >= cap:
                break
        return out

    def check_container_status(self, container_id: str) -> dict:
        """Live read of a container's publish state — used to reconcile after
        a ``media_publish`` timeout, which is an unknown outcome, never a
        failure. A container whose ``status_code`` reports ``PUBLISHED``
        means the publish already succeeded server-side even though this
        client never saw the response.

        Only ``status_code``/``id``/``status`` are requested — a container
        has no ``permalink`` field (see ``_fetch_permalink``); when
        ``PUBLISHED``, the permalink is fetched in a separate, best-effort
        call.

        OPEN QUESTION (not settled here — do not assume either way):
        ``media_publish`` returns a *new* media id for the published post,
        which may differ from the container/creation id used to reach this
        method. This method only ever GETs the container's own id and
        returns that id back as ``media_id`` — if Graph in fact mints a
        distinct media id on publish, this hands the caller the wrong id.
        Settling this requires publishing a real Reel end-to-end and
        diffing the container id returned by ``create_container`` against
        the id ``media_publish`` returns for the same publish — out of
        scope here."""
        body = self._get(
            f"{self._base}/{container_id}",
            op="check_container_status",
            params={"fields": "status_code,id,status"},
            headers=self._auth_headers,
        )
        status_code = body.get("status_code")
        media_id = body.get("id")
        permalink = (
            self._fetch_permalink(media_id) if status_code == "PUBLISHED" and media_id else None
        )
        return {
            "status_code": status_code,
            "media_id": media_id,
            "permalink": permalink,
            "status": body.get("status"),  # Meta's own text, e.g. why an ERROR
        }


# --- Durable queue wiring (see queue.py; pattern mirrors youtube_adapter.py) ---

PLATFORM = "instagram"
STATUS_QUEUED, STATUS_SUBMITTING, STATUS_UPLOADED = "queued", "submitting", "uploaded"
STATUS_PUBLISHED = "published"

#: Containers this adapter created, and whether rupload accepted their bytes. A
#: container recorded here with no ``uploaded_at`` never got its bytes (the pass died or
#: broke off mid-upload): it can never turn ``FINISHED`` and nothing was ever published
#: from it (``media_publish`` runs only after the upload), so the next pass drops it and
#: starts a fresh one instead of polling it until Meta expires it a day later (the
#: rehearsal found that loop, 2026-12-04). A container with no record at all (created
#: before this table, or by another path) is polled as before: only a proven
#: never-uploaded container is dropped, so one still processing is never re-uploaded.
_UPLOADS_SCHEMA = """
CREATE TABLE IF NOT EXISTS instagram_container_uploads (
    container_id TEXT PRIMARY KEY, delivery_id INTEGER NOT NULL, uploaded_at TEXT
)
"""


def _note_container(conn, delivery_id: int, container_id: str, uploaded: bool) -> None:
    conn.execute(_UPLOADS_SCHEMA)
    conn.execute(
        "INSERT OR REPLACE INTO instagram_container_uploads VALUES (?, ?, ?)",
        (container_id, delivery_id, datetime.now(timezone.utc).isoformat() if uploaded else None),
    )
    conn.commit()


def _never_uploaded(conn, container_id: str) -> bool:
    """True only for a container recorded as created whose upload never completed."""
    conn.execute(_UPLOADS_SCHEMA)
    row = conn.execute(
        "SELECT uploaded_at FROM instagram_container_uploads WHERE container_id=?",
        (container_id,),
    ).fetchone()
    return row is not None and row[0] is None


# Ceiling on a single container-create-through-publish attempt's worker
# lease — a worker that dies mid-attempt frees this window for another
# worker (or this one, on retry) to reclaim.
LEASE_SEC = 900


def _account_of(reels) -> Optional[str]:
    """The account the client publishes against, or None.

    Read off the CLIENT because that is the object holding the credential
    that was actually used; the adapter above it never sees one. `None` when
    the client exposes no account identity -- an honest unknown, which is what
    the `destination_account` column stores. `InstagramReelsAdapter.account_id`
    is pinned by a test, so a rename cannot quietly turn every receipt into
    that unknown.
    """
    return getattr(reels, "account_id", None)


@dataclass(frozen=True, slots=True)
class InstagramPublishResult:
    media_id: str
    permalink: Optional[str]


class InstagramShortsAdapter:
    """Publish a single ``ShortPublishRecord`` short to Instagram, durably
    queued through ``queue.py``."""

    def __init__(
        self,
        reels: InstagramReelsAdapter,
        worker_id: str = "adapter",
        *,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        prepare_video: Callable[[bytes], bytes] | None = None,
    ):
        self._prepare_video = prepare_video
        self._in_spec: dict[int, bytes] = {}
        self._reels = reels
        self._worker_id = worker_id
        self._sleep = sleep
        self._monotonic = monotonic

    def _await_ready(self, container_id: str) -> dict:
        """Poll the container until Meta has finished with it; returns the
        last status read (``FINISHED``, ``PUBLISHED`` or ``EXPIRED``).
        ``ERROR`` raises permanent, naming Meta's status text. Still
        processing when ``CONTAINER_READY_TIMEOUT_S`` runs out raises
        ``InstagramContainerPendingError``: the container is kept and the next
        pass resumes it, without spending one of the row's ordinary tries."""
        deadline = self._monotonic() + CONTAINER_READY_TIMEOUT_S
        while True:
            status = self._reels.check_container_status(container_id)
            code = status.get("status_code")
            if code in ("FINISHED", "PUBLISHED", "EXPIRED"):
                return status
            if code == "ERROR":
                raise InstagramPermanentError(
                    f"Meta could not process media container {container_id}: "
                    f"{status.get('status') or 'no status text'} — re-encode and resubmit"
                )
            if self._monotonic() >= deadline:
                raise InstagramContainerPendingError(
                    f"media container {container_id} still {code or 'without a status'} after "
                    f"{CONTAINER_READY_TIMEOUT_S}s; the next pass resumes it"
                )
            self._sleep(CONTAINER_READY_POLL_S)

    def _take_lease(self, conn, delivery_id: int) -> None:
        lease_expires = (datetime.now(timezone.utc) + timedelta(seconds=LEASE_SEC)).isoformat()
        if not acquire_lease(conn, delivery_id, self._worker_id, lease_expires):
            raise RuntimeError(
                f"delivery {delivery_id} is leased by another worker — refusing to "
                "risk a duplicate media container"
            )

    def _in_spec_bytes(self, delivery_id: int, video_bytes: bytes) -> bytes:
        """The Reels in-spec delivery bytes, built once per delivery. A failed
        transcode or gate is permanent and no container exists yet (#399)."""
        if delivery_id not in self._in_spec:
            try:
                self._in_spec[delivery_id] = (self._prepare_video or make_in_spec_bytes)(
                    video_bytes
                )
            except ReelsSpecError as exc:
                raise InstagramPermanentError(str(exc)) from exc
        return self._in_spec[delivery_id]

    def _finished_after_timeout(self, handle: ContainerHandle, video_bytes: bytes) -> bool:
        """After rupload's ProcessingFailedError, whether the SAME container
        went on to finish (``PFE_RESCUE_WAIT_S``). Polls; still processing, it
        POSTs the same bytes into that container once (a refusal such as "not
        in the status to upload a video" just means Meta is still at it) and
        polls again. ``ERROR``/``EXPIRED`` or still processing returns False and
        the caller starts over on a fresh container. Nothing is published here."""
        for repost in (False, True):
            if repost:
                try:
                    self._reels.upload_video(handle.upload_url, video_bytes)
                except InstagramUploadError:
                    pass
            deadline = self._monotonic() + PFE_RESCUE_WAIT_S
            while True:
                code = self._reels.check_container_status(handle.container_id).get("status_code")
                if code in ("FINISHED", "PUBLISHED"):
                    return True
                if code in ("ERROR", "EXPIRED") or self._monotonic() >= deadline:
                    break
                self._sleep(CONTAINER_READY_POLL_S)
            if code in ("ERROR", "EXPIRED"):
                return False
        return False

    def _create_and_upload(
        self, conn, delivery_id: int, from_status: str, payload, video_bytes: bytes
    ) -> str:
        """Lease, create a container, persist it, upload; returns its id.
        A failed upload starts over on a fresh container, ``UPLOAD_ATTEMPTS``
        tries in all; the last failure is raised naming the earlier ones, which
        the row's error_detail otherwise never saw (delivery 373, 2026-11-27).
        Only ``media_publish`` posts, and it is never called on a container
        that has not read FINISHED, so starting over never risks a duplicate.
        A try that hits Meta's processing timeout first gives that container
        the chance to finish (``_finished_after_timeout``) and keeps it if it
        does. When
        every try failed with Meta's processing timeout the row drops its last
        container and the pass ends retryable (``InstagramUploadTimeoutError``).
        The in-spec file is made, and gated, before the first container; every
        try uploads those same bytes."""
        # Refused before the lease or any state change: nothing goes to Meta.
        _refuse_over_hashtag_cap(payload.caption, f"instagram delivery {delivery_id}")
        video_bytes = self._in_spec_bytes(delivery_id, video_bytes)
        earlier: list[str] = []
        for attempt in range(1, UPLOAD_ATTEMPTS + 1):
            self._take_lease(conn, delivery_id)
            transition(conn, delivery_id, from_status, STATUS_SUBMITTING)
            handle = self._reels.create_container(payload)
            # Persist BEFORE upload/publish — the create call above put a
            # live container on the platform; this write makes it
            # recoverable by reconciliation instead of orphaned.
            transition(
                conn,
                delivery_id,
                STATUS_SUBMITTING,
                STATUS_UPLOADED,
                platform_upload_id=handle.container_id,
            )
            _note_container(conn, delivery_id, handle.container_id, uploaded=False)
            from_status = STATUS_UPLOADED
            try:
                self._reels.upload_video(handle.upload_url, video_bytes)
            except InstagramUploadError as exc:
                if _RUPLOAD_PROCESSING_TIMEOUT in str(exc) and self._finished_after_timeout(
                    handle, video_bytes
                ):
                    _note_container(conn, delivery_id, handle.container_id, uploaded=True)
                    return handle.container_id
                if attempt == UPLOAD_ATTEMPTS:
                    tries = "; ".join(f"{i}) {e}" for i, e in enumerate(earlier, 1))
                    summary = (
                        f"{exc} [try {attempt} of {attempt}; earlier tries: {tries or 'none'}]"
                    )
                    if all(_RUPLOAD_PROCESSING_TIMEOUT in e for e in [*earlier, str(exc)]):
                        if not transition(
                            conn, delivery_id, STATUS_UPLOADED, STATUS_QUEUED,
                            platform_upload_id=None,
                        ):  # fmt: skip
                            raise InstagramRetryableError(
                                f"delivery {delivery_id} changed while dropping container "
                                f"{handle.container_id}; the next pass reconciles it: {summary}"
                            ) from exc
                        raise InstagramUploadTimeoutError(
                            f"{summary} — Meta's processing timed out on every try; "
                            "retried on a later pass"
                        ) from exc
                    raise InstagramUploadError(summary) from exc
                earlier.append(str(exc)[:_RUPLOAD_MESSAGE_MAX])
                self._sleep(UPLOAD_RETRY_BACKOFF_S * attempt)
                continue
            except OSError as exc:  # requests' errors are OSErrors; a refusal is not
                # The connection broke off with nothing rupload answered: the
                # container may hold part of the bytes and can never finish. Nothing
                # was published from it, so the row lets it go and the next pass
                # uploads to a fresh one (counted as an ordinary retry).
                dropped = transition(
                    conn, delivery_id, STATUS_UPLOADED, STATUS_QUEUED, platform_upload_id=None
                )
                raise InstagramRetryableError(
                    f"the upload to container {handle.container_id} broke off "
                    f"({type(exc).__name__}: {exc}); "
                    + (
                        "container dropped, the next pass uploads to a fresh one"
                        if dropped
                        else "the row changed meanwhile; the next pass reconciles it"
                    )
                ) from exc
            _note_container(conn, delivery_id, handle.container_id, uploaded=True)
            return handle.container_id
        raise AssertionError("unreachable: the last attempt returns or raises")

    def publish(
        self, record: ShortPublishRecord, *, conn, delivery_id: int, video_bytes: bytes
    ) -> InstagramPublishResult:
        payload = record.payloads.instagram
        if payload is None:
            raise ValueError(f"short_index={record.short_index} carries no Instagram payload")

        existing = find_delivery(conn, record.project_name, record.short_index, PLATFORM)
        current_status = existing["status"] if existing else STATUS_QUEUED
        container_id, media_id, permalink = (
            self._reconcile(existing, conn, delivery_id) if existing else (None, None, None)
        )
        if existing and container_id is None and existing.get("platform_upload_id"):
            current_status = STATUS_QUEUED  # ``_reconcile`` started it over

        try:
            return self._publish(
                record, payload, conn, delivery_id, current_status, video_bytes,
                container_id, media_id, permalink,
            )  # fmt: skip
        finally:
            self._in_spec.pop(delivery_id, None)

    def _publish(
        self, record, payload, conn, delivery_id, current_status, video_bytes,
        container_id, media_id, permalink,
    ) -> InstagramPublishResult:  # fmt: skip
        created_here = container_id is None
        if created_here:
            container_id = self._create_and_upload(
                conn, delivery_id, current_status, payload, video_bytes
            )
            current_status = STATUS_UPLOADED
        elif media_id is None:
            # A resumed container is polled for up to CONTAINER_READY_TIMEOUT_S
            # under drain_queue's shorter, pass-start lease: renew it first.
            self._take_lease(conn, delivery_id)

        if media_id is None:
            # Meta processes the upload after it returns: publishing before
            # the container is FINISHED fails (9007/2207027). Wait, on the
            # fresh and the resumed path alike.
            ready = self._await_ready(container_id)
            if ready["status_code"] == "EXPIRED" and not created_here:
                # A resumed container that expired while we waited can never
                # be published and nothing was published from it: start over,
                # as ``_reconcile`` does for one it reads as EXPIRED.
                self._start_over(conn, delivery_id, current_status, container_id)
                container_id = self._create_and_upload(
                    conn, delivery_id, STATUS_QUEUED, payload, video_bytes
                )
                current_status, created_here = STATUS_UPLOADED, True
                ready = self._await_ready(container_id)
            if ready["status_code"] == "EXPIRED":
                raise InstagramPermanentError(
                    f"container expired right after it was created ({container_id}); "
                    "recreate it and re-upload"
                )
            if ready["status_code"] == "PUBLISHED":  # never publish a second time
                media_id, permalink = ready.get("media_id"), ready.get("permalink")

        if media_id is None:
            # ``ContainerHandle.created_at`` isn't persisted in queue.py's
            # schema; on a resumed container assume "just created" so the
            # local expiry check never false-refuses — an actually-expired
            # container still fails via the Graph API's own error.
            resume_handle = ContainerHandle(container_id, "", datetime.now(timezone.utc))
            result = self._reels.publish_container(resume_handle)
            media_id, permalink = result["media_id"], result["permalink"]

        transition(
            conn,
            delivery_id,
            current_status,
            STATUS_PUBLISHED,
            platform_post_id=media_id,
            permalink=permalink,
            published_at_source=PLATFORM_CONFIRMED,
            # The IG user this adapter published against, as held at
            # construction -- see the note in ``facebook_adapter`` for why it
            # is recorded here and never re-read from credentials later.
            destination_account=_account_of(self._reels),
        )
        return InstagramPublishResult(media_id=media_id, permalink=permalink)

    @staticmethod
    def _start_over(conn, delivery_id: int, status: str, container_id: str) -> None:
        """Drop an EXPIRED container through ``queue.restart_delivery`` (row back
        to queued, attempts reset). Only EXPIRED proves nothing can publish from
        it. A container still ``IN_PROGRESS`` is never dropped: it can still
        turn ``FINISHED`` (seen ~15 min after a row was failed), a
        ``media_publish`` whose answer was lost may be behind a resumed one,
        and ``queue recover-terminal`` refuses such a container as live."""
        if not restart_delivery(conn, delivery_id, status):
            raise InstagramRetryableError(
                f"delivery {delivery_id} changed while container {container_id} was "
                "dropped as expired; the next pass reconciles it"
            )

    def _reconcile(
        self, existing: dict, conn, delivery_id: int
    ) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        """Mirrors ``youtube_adapter.YouTubeShortsAdapter._reconcile``: a
        ``media_publish`` timeout is an unknown outcome, never a failure.
        Checks the persisted container's live status before ever creating a
        second container or re-publishing. Returns
        ``(container_id, media_id, permalink)`` — ``media_id`` is non-``None``
        only when the publish is confirmed, so callers never re-create or
        re-publish on a live-outcome retry."""
        container_id = existing.get("platform_upload_id")
        if not container_id:
            return None, None, None
        if existing.get("platform_post_id"):
            return container_id, existing["platform_post_id"], existing.get("permalink")
        status = self._reels.check_container_status(container_id)
        if status.get("status_code") == "PUBLISHED":
            return container_id, status.get("media_id"), status.get("permalink")
        if status.get("status_code") == "EXPIRED":
            # An expired container can never be published; nothing was ever
            # published from it, so a fresh one cannot duplicate. The row
            # starts over (queued, attempts reset) and the caller creates it.
            self._start_over(conn, delivery_id, existing["status"], container_id)
            return None, None, None
        if status.get("status_code") != "FINISHED" and _never_uploaded(conn, container_id):
            # Its bytes never arrived (see ``_UPLOADS_SCHEMA``): it can't finish and
            # nothing was published from it. Let it go and start a fresh container now,
            # keeping the row's tries (a pass that dies every time still runs out).
            if not transition(
                conn, delivery_id, existing["status"], STATUS_QUEUED, platform_upload_id=None
            ):
                raise InstagramRetryableError(
                    f"delivery {delivery_id} changed while dropping container {container_id} "
                    "whose upload never completed; the next pass reconciles it"
                )
            logger.warning(
                "instagram: delivery %s dropped container %s (%s): its upload never completed",
                delivery_id, container_id, status.get("status_code") or "no status",
            )  # fmt: skip
            return None, None, None
        return container_id, None, None
