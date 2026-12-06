"""Facebook Reels publishing adapter. Mirrors ``instagram_adapter.py``'s
structure, error classes, and host-allowlist approach."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional
from urllib.parse import urlsplit

import requests

from gomoveshift.publishing.first_comment import (
    delete_graph_comment,
    edit_graph_comment,
    post_graph_comment,
    read_graph_comment,
    replace_graph_comment,
)
from gomoveshift.publishing.meta_auth import graph_error_tag
from gomoveshift.publishing.meta_graph import (
    META_THROTTLE_CODES,
    graph_base_url,
    graph_get,
    graph_post,
)
from gomoveshift.publishing.models import FacebookPayload, ShortPublishRecord
from gomoveshift.publishing.queue import PUBLISHED_AT_PLATFORM_CONFIRMED as PLATFORM_CONFIRMED
from gomoveshift.publishing.queue import PUBLISHED_AT_PLATFORM_RECONCILED as PLATFORM_RECONCILED
from gomoveshift.publishing.queue import PUBLISHED_AT_PLATFORM_SCHEDULED as PLATFORM_SCHEDULED
from gomoveshift.publishing.queue import (
    acquire_lease,
    find_delivery,
    restart_delivery,
    transition,
)

#: Exact-host allowlist for any upload URL, checked before any bytes are sent.
ALLOWED_UPLOAD_HOSTS = frozenset({"rupload.facebook.com", "graph.facebook.com"})
#: ``(connect, read)`` bound for a reel's byte upload. While the body is sent
#: urllib3 applies the connect bound to each 16 KB block, and GRAPH_TIMEOUT's
#: 10 s cut 4K reels off again and again ("The write operation timed out":
#: one reel took 109 hourly drains, Day 17 on 2026-12-02 failed three). A
#: minute per block still catches a dead connection.
UPLOAD_TIMEOUT = (60, 300)
#: How many times one byte upload carries on from the bytes Facebook holds
#: after its send breaks off; each must have gained bytes since the last.
UPLOAD_RESUMES = 5
#: Reads of a reel that is still processing after finish, ``READBACK_WAIT_S``
#: apart, before it is left to the next drain. Seven reels (2026-11-27 to
#: 2026-12-02) read "processing" once, right after finish, and so waited a
#: whole hourly drain to be marked published, with their first comment held
#: back as long. A failed or missing reel is never read again.
READBACK_TRIES = 6
READBACK_WAIT_S = 20
_sleep = time.sleep  # the wait between reads; tests replace it
#: Graph returns ``permalink_url`` RELATIVE ("/reel/<video id>/"); the web
#: origin that makes it clickable is not part of the API response.
WEB_ORIGIN = "https://www.facebook.com"
MIN_SCHEDULE_LEAD = timedelta(minutes=10)  # scheduled_publish_time bounds
MAX_SCHEDULE_LEAD = timedelta(days=29)
VALID_VIDEO_STATES = frozenset({"DRAFT", "SCHEDULED", "PUBLISHED"})
_AUTH_ERROR_CODES = frozenset({190})
_AUTH_ERROR_SUBCODES = frozenset({458, 459, 460, 463, 467})
_RATE_LIMIT_CODES = META_THROTTLE_CODES


class FacebookPublishError(Exception):  # queue_state names the queue.py state this maps to
    queue_state: str = "failed_permanent"


class FacebookAuthBlockedError(FacebookPublishError):
    queue_state = "auth_blocked"


class FacebookRetryableError(FacebookPublishError):
    queue_state = "retry_wait"


class FacebookRateLimitedError(FacebookRetryableError):
    """Meta's rate limit (``meta_graph.META_THROTTLE_CODES``): the app or Page must
    wait; the post is fine. The handler turns it into a throttle that charges no
    attempt. ``retry_after_s``, when set, is Meta's own wait (``meta_graph.throttle_wait``)."""

    throttle = True


class FacebookFinishUnknownError(FacebookRetryableError):
    """The retained upload may have published; retry only its status read."""


class FacebookPermanentError(FacebookPublishError):  # message names the recovery action
    queue_state = "failed_permanent"


class UnsafeUploadHostError(FacebookPermanentError):  # upload URL failed the host allowlist
    pass


ScheduleWindowError = FacebookPermanentError  # scheduled_publish_time outside the API's bounds


@dataclass(frozen=True, slots=True)
class UploadHandle:
    video_id: str
    upload_url: str


def _raise_for_graph_error(status_code: int, body: dict) -> None:
    """Classify a Graph API error. Never includes the token — only the
    platform's own error body fields."""
    error = (body or {}).get("error") or {}
    code, subcode = error.get("code"), error.get("error_subcode")
    message = str(error.get("message") or "unknown Graph API error")
    tag = graph_error_tag(status_code, error)
    if code in _AUTH_ERROR_CODES or subcode in _AUTH_ERROR_SUBCODES:
        raise FacebookAuthBlockedError(f"{tag} Meta access token expired or revoked; reauthorize")
    if code in _RATE_LIMIT_CODES:
        raise FacebookRateLimitedError(f"{tag} Meta rate limit: {message}")
    if status_code >= 500:
        raise FacebookRetryableError(f"{tag} transient Graph API error: {message}")
    raise FacebookPermanentError(
        f"{tag} Graph API rejected the request: {message} — "
        "review the media/description against Meta content policy and resubmit"
    )


def reel_permalink(video_id: str) -> str:
    """The reel's public URL, derived from the video id alone. Graph's own
    ``permalink_url`` for a reel is exactly this path, so the delivery never has to survive a readback to record
    where it published."""
    return f"{WEB_ORIGIN}/reel/{video_id}/"


def absolute_permalink(url: Optional[str]) -> Optional[str]:
    """Graph's relative ``permalink_url`` made clickable; already-absolute
    values and ``None`` pass through untouched."""
    if not url:
        return None
    return url if urlsplit(url).scheme else f"{WEB_ORIGIN}{url}"


def _validate_schedule_window(scheduled_at: datetime, now: datetime | None = None) -> int:
    """Unix timestamp, or raises ``ScheduleWindowError`` naming the bound."""
    if not isinstance(scheduled_at, datetime) or scheduled_at.utcoffset() is None:
        raise ScheduleWindowError("scheduled_publish_time requires a timezone-aware datetime")
    lead = scheduled_at - (now or datetime.now(timezone.utc))
    if lead <= MIN_SCHEDULE_LEAD:
        raise ScheduleWindowError(f"scheduled_publish_time must be more than {MIN_SCHEDULE_LEAD}")
    if lead > MAX_SCHEDULE_LEAD:
        raise ScheduleWindowError(f"scheduled_publish_time must be at most {MAX_SCHEDULE_LEAD}")
    return int(scheduled_at.timestamp())


def _validate_finish_intent(
    video_state: str, scheduled_publish_time: datetime | None
) -> int | None:
    """Check the complete request before a caller creates an upload session."""
    if video_state not in VALID_VIDEO_STATES:
        raise FacebookPermanentError(
            f"video_state must be one of {sorted(VALID_VIDEO_STATES)}, got {video_state!r}"
        )
    if video_state == "SCHEDULED":
        if scheduled_publish_time is None:
            raise ScheduleWindowError("video_state=SCHEDULED requires scheduled_publish_time")
        return _validate_schedule_window(scheduled_publish_time)
    if scheduled_publish_time is not None:
        raise ScheduleWindowError("scheduled_publish_time requires video_state=SCHEDULED")
    return None


class FacebookReelsAdapter:
    """Publishes a single Reel via the Facebook Graph API `video_reels` endpoint."""

    def __init__(self, credentials, session=None, graph_version=None):
        self._page_id = credentials["page_id"]
        self._access_token = credentials["page_access_token"]
        graph_version = graph_version or credentials.get("graph_version")
        self._base = graph_base_url(graph_version)
        self._session = session or requests.Session()

    @property
    def account_id(self) -> str:
        """The Page every request from this client is addressed to. Public
        because the delivery receipt records WHERE a post landed and
        this is the only object that knows."""
        return self._page_id

    def _post(self, url: str, **kwargs) -> dict:
        return graph_post(self._session, url, _raise_for_graph_error, **kwargs)

    def _get(self, url: str, **kwargs) -> dict:
        return graph_get(self._session, url, _raise_for_graph_error, **kwargs)

    def post_comment(self, object_id: str, text: str, also_accept: Iterable[str] = ()) -> str:
        """Post a top-level comment on ``object_id`` (first-comment drain).
        A permission-class error raises ``CommentPermissionError`` naming
        ``pages_manage_engagement``. ``also_accept`` is the texts a relink replaced: one already
        live raises ``first_comment.PriorCommentLiveError`` and nothing is posted."""
        return post_graph_comment(
            self._session,
            self._base,
            object_id,
            text,
            self._access_token,
            text_field="message",
            permission="pages_manage_engagement",
            raise_for_error=_raise_for_graph_error,
            also_accept=also_accept,
            own_id=self._page_id,
            post_beside_foreign=True,
            report_duplicates=True,
        )

    def edit_comment(self, comment_id: str, text: str, object_id: str | None = None) -> str | None:
        """Edit the Page's own comment in place (``POST /{comment-id}`` ``message=``). When Graph
        refuses the edit and ``object_id`` is known, delete it and post ``text`` instead (never
        two comments, never a post before the delete is confirmed). Returns the id of the comment
        that now says ``text`` when it is a new one, else ``None`` (edited in place)."""
        kwargs = {
            "permission": "pages_manage_engagement",
            "raise_for_error": _raise_for_graph_error,
        }
        try:
            edit_graph_comment(
                self._session, self._base, comment_id, text, self._access_token, **kwargs
            )
        except FacebookPermanentError:
            if not object_id:
                raise
            return replace_graph_comment(
                self._session, self._base, object_id, comment_id, text, self._access_token,
                text_field="message", own_id=self._page_id, **kwargs,
            )  # fmt: skip
        return None

    def read_comment(self, comment_id: str, object_id: str | None = None) -> str | None:
        """The text comment ``comment_id`` says now (``.author`` is who wrote it), or ``None``
        when Graph says it is gone (confirmed by listing ``object_id`` when given)."""
        return read_graph_comment(
            self._session, self._base, comment_id, self._access_token,
            text_field="message", permission="pages_manage_engagement",
            raise_for_error=_raise_for_graph_error, object_id=object_id,
        )  # fmt: skip

    def own_id(self) -> str:
        """Our own account id: what a comment's author must be for it to be ours."""
        return self._page_id

    def list_recent_videos(self, limit: int = 50) -> list:
        """Read-only: the Page's latest reels and videos (each edge newest first), for
        the day-reel already-live check. Publishes nothing."""
        found = []
        for edge in ("video_reels", "videos"):
            body = self._get(
                f"{self._base}/{self._page_id}/{edge}",
                params={
                    "fields": "id,description,permalink_url,created_time",
                    "limit": limit,
                    "access_token": self._access_token,
                },
            )
            found.extend(body.get("data") or [])
        return found

    def list_recent_posts(self, limit: int = 50) -> list:
        """Read-only: the Page's latest published posts (newest first) with their first
        comments, for the day reel's photo post time when the media bridge spool has no
        row for it. Publishes nothing."""
        body = self._get(
            f"{self._base}/{self._page_id}/published_posts",
            params={
                "fields": "id,message,created_time,comments.limit(5){message,from}",
                "limit": limit,
                "access_token": self._access_token,
            },
        )
        return list(body.get("data") or [])

    def delete_comment(self, comment_id: str, object_id: str | None = None) -> None:
        """Delete the Page's own comment (``DELETE /{comment-id}``)."""
        delete_graph_comment(
            self._session, self._base, comment_id, self._access_token,
            text_field="message", permission="pages_manage_engagement", raise_for_error=_raise_for_graph_error,
            object_id=object_id,
        )  # fmt: skip

    def start_upload(self) -> UploadHandle:
        body = self._post(
            f"{self._base}/{self._page_id}/video_reels",
            data={"upload_phase": "start", "access_token": self._access_token},
        )
        return UploadHandle(video_id=body["video_id"], upload_url=body["upload_url"])

    def upload_video(self, upload_url: str, video_bytes: bytes) -> None:
        parsed = urlsplit(upload_url)
        if parsed.scheme != "https" or parsed.hostname not in ALLOWED_UPLOAD_HOSTS:
            raise UnsafeUploadHostError(
                f"refusing upload to {parsed.scheme}://{parsed.hostname}: not an allowlisted host"
            )
        size = len(video_bytes)
        video_id = parsed.path.rstrip("/").rsplit("/", 1)[-1]
        offset, resumes = 0, 0
        while True:
            try:
                self._post(
                    upload_url,
                    headers={
                        "Authorization": f"OAuth {self._access_token}",
                        "offset": str(offset),
                        "file_size": str(size),
                    },
                    data=memoryview(video_bytes)[offset:],
                    timeout=UPLOAD_TIMEOUT,
                )
                return
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
                # Facebook keeps the bytes it took before the send broke off:
                # carry on from there (Meta's documented resume) rather than
                # leave the next drain to start the whole reel again (#758).
                held = self._bytes_held(video_id) if video_id.isdigit() else None
                if held == size:
                    return
                if held is None or not offset < held < size or resumes >= UPLOAD_RESUMES:
                    raise
                offset, resumes = held, resumes + 1

    def _bytes_held(self, video_id: str) -> int | None:
        """How many bytes of ``video_id``'s upload Facebook holds, or ``None``
        when that can't be read or makes no sense."""
        try:
            body = self._get(
                f"{self._base}/{video_id}",
                params={"fields": "status", "access_token": self._access_token},
            )
        except (FacebookPublishError, requests.exceptions.RequestException):
            return None
        status = body.get("status") if isinstance(body.get("status"), dict) else {}
        uploading = status.get("uploading_phase")
        held = uploading.get("bytes_transferred") if isinstance(uploading, dict) else None
        return held if type(held) is int and held >= 0 else None

    def finish_upload(
        self,
        upload: UploadHandle,
        payload: FacebookPayload,
        video_state: str,
        scheduled_publish_time: datetime | None = None,
    ) -> dict:
        scheduled_timestamp = _validate_finish_intent(video_state, scheduled_publish_time)
        data = {
            "upload_phase": "finish",
            "video_id": upload.video_id,
            "video_state": video_state,
            "description": payload.description,
            "access_token": self._access_token,
        }
        if scheduled_timestamp is not None:
            data["scheduled_publish_time"] = scheduled_timestamp
        body = self._post(f"{self._base}/{self._page_id}/video_reels", data=data)
        return {
            "video_id": upload.video_id,
            "success": body.get("success"),
            "post_id": body.get("post_id"),
        }

    def update_description(self, video_id: str, text: str) -> dict:
        """Rewrite a published Reel's description, then read it back.

        ``POST /<video-id>`` with ``description`` (Page token, ``pages_manage_posts``);
        the GET with ``fields=description`` returns what is live so the caller can
        confirm the edit landed before it records anything."""
        url = f"{self._base}/{video_id}"
        self._post(url, data={"description": text, "access_token": self._access_token})
        body = self._get(url, params={"fields": "description", "access_token": self._access_token})
        return {"video_id": video_id, "description": body.get("description")}

    def check_video_status(self, video_id: str) -> dict:
        """Live read of a Reel's publish state — used to reconcile after a
        ``upload_phase=finish`` timeout, an unknown outcome, never a
        failure. A published reel means the finish call already succeeded
        server-side, so the caller must not finish it again.

        The publish outcome is ``status.publishing_phase.publish_status``.
        It is NOT ``status.video_status``, which reads ``ready`` on a live
        published reel and never ``PUBLISHED`` — keying off that field
        (Graph v21.0) makes this check answer
        "not published" for every real reel, which is the one answer that
        lets a retry publish a duplicate.

        ``processing_failed`` is present (True) only when Graph reports the
        video itself failed: ``video_status`` or ``processing_phase.status``
        reads ``error``. Such a reel never goes live."""
        body = self._get(
            f"{self._base}/{video_id}",
            params={"fields": "status,permalink_url", "access_token": self._access_token},
        )
        status = body.get("status") if isinstance(body.get("status"), dict) else {}
        publishing = status.get("publishing_phase")
        publishing = publishing if isinstance(publishing, dict) else {}
        uploading = status.get("uploading_phase")
        uploading = uploading if isinstance(uploading, dict) else {}
        processing = status.get("processing_phase")
        processing = processing if isinstance(processing, dict) else {}
        phase = publishing.get("publish_status")
        result = {
            "published": str(phase).lower() == "published",
            "permalink": absolute_permalink(body.get("permalink_url")) or reel_permalink(video_id),
        }
        # Only both phases read explicitly prove no finish ran: Graph refuses
        # a finish before every byte lands, and publishing starts once one is
        # accepted. A missing phase proves nothing, so the key is absent.
        if (
            uploading.get("status") in ("not_started", "in_progress")
            and publishing.get("status") == "not_started"
        ):
            result["finish_never_ran"] = True
        if "error" in (status.get("video_status"), processing.get("status")):
            result["processing_failed"] = True
        return result


# --- Durable queue wiring (see queue.py; pattern mirrors instagram_adapter.py) ---

PLATFORM = "facebook"
STATUS_QUEUED, STATUS_SUBMITTING, STATUS_UPLOADED = "queued", "submitting", "uploaded"
STATUS_PUBLISHED = "published"
STATUS_AWAITING_FACEBOOK_RECONCILE = "awaiting_facebook_reconcile"

# Ceiling on a single start-through-finish attempt's worker lease — a
# worker that dies mid-attempt frees this window for another worker (or
# this one, on retry) to reclaim.
LEASE_SEC = 900


def due_schedule(record: ShortPublishRecord, now: datetime | None = None) -> "datetime | None":
    """The instant Facebook should publish this short, or ``None`` to publish
    on the call.

    ``make_facebook_handler`` never passed a ``scheduled_publish_time``, so
    ``record.schedule`` -- the slot the scheduler picked for this short -- was
    ignored and every reel published the moment the queue drained it. The
    per-platform slot wins over the shared one: the schedule lists a platform in
    ``scheduled_at_utc_by_platform`` only when it actually resolved a
    different hour for it, so using the shared slot would publish at a time
    the scheduler deliberately moved this platform off.

    Only an arrived slot is ``None``. A future slot inside the API's minimum
    scheduling lead is retryable until it is due, never an early publication.
    Normal queue drains at or after the slot retain immediate publication.
    """
    schedule = record.schedule
    when = schedule.scheduled_at_utc_by_platform.get(PLATFORM) or schedule.scheduled_at_utc
    if when is None:
        return None
    if not isinstance(when, datetime) or when.utcoffset() is None:
        raise ScheduleWindowError("record schedule requires a timezone-aware datetime")
    lead = when - (now or datetime.now(timezone.utc))
    if lead <= timedelta(0):
        return None
    if lead <= MIN_SCHEDULE_LEAD:
        raise FacebookRetryableError("Facebook schedule is not due; retry at the requested time")
    return when


def _account_of(reels) -> "Optional[str]":
    """The account the client publishes against, or None.

    Read off the CLIENT because that is the object holding the credential
    that was actually used; the adapter above it never sees one. `None` when
    the client does not expose an account identity (an injected test double,
    or a future client for a platform with no such notion) -- an honest
    unknown, which is exactly what the `destination_account` column stores.
    `FacebookReelsAdapter.account_id` is pinned by a test, so renaming it
    cannot quietly turn every receipt into that unknown.
    """
    return getattr(reels, "account_id", None)


@dataclass(frozen=True, slots=True)
class FacebookPublishResult:
    video_id: str
    permalink: Optional[str]


class FacebookShortsAdapter:
    """Publish a single ``ShortPublishRecord`` short to Facebook, durably
    queued through ``queue.py``. Mirrors ``InstagramShortsAdapter``, with
    Facebook's three-phase upload (start/upload/finish) standing in for
    Instagram's create/upload/publish.

    ``platform_post_id`` stores the bare video id, never packed JSON, and
    the permalink is derived from it (``reel_permalink``) and written in
    the SAME transition that marks the row published — ``transition``
    refuses every write once a row is terminal, so a permalink fetched
    afterwards could never be stored. A resumed, already-confirmed delivery
    returns ``permalink=None`` with no network call; its row already
    carries one."""

    def __init__(self, reels: FacebookReelsAdapter, worker_id: str = "adapter"):
        self._reels = reels
        self._worker_id = worker_id

    def publish(
        self,
        record: ShortPublishRecord,
        *,
        conn,
        delivery_id: int,
        video_bytes: bytes,
        video_state: str = "PUBLISHED",
        scheduled_publish_time: datetime | None = None,
    ) -> FacebookPublishResult:
        existing = find_delivery(conn, record.project_name, record.short_index, PLATFORM)
        if existing and (
            existing.get("platform_upload_id")
            or existing.get("platform_post_id")
            or existing["status"] == STATUS_AWAITING_FACEBOOK_RECONCILE
        ):
            reconciled = self._reconcile(existing, conn=conn, delivery_id=delivery_id)
            if reconciled is not None:
                return reconciled
            existing = find_delivery(conn, record.project_name, record.short_index, PLATFORM)
        payload = record.payloads.facebook
        if payload is None:
            raise ValueError(f"short_index={record.short_index} carries no Facebook payload")
        if video_state == "DRAFT":
            raise FacebookPermanentError(
                "queued Facebook DRAFT is unsupported; no draft receipt lifecycle exists"
            )

        # The parameters stay an override for a caller that names both; with
        # them at their defaults the record's own slot decides.
        if scheduled_publish_time is None and video_state == "PUBLISHED":
            scheduled_publish_time = due_schedule(record)
            if scheduled_publish_time is not None:
                video_state = "SCHEDULED"
        _validate_finish_intent(video_state, scheduled_publish_time)

        upload_account = _account_of(self._reels)
        if not isinstance(upload_account, str) or not upload_account.strip():
            raise FacebookPermanentError("Facebook upload requires a known account identity")
        upload_account = upload_account.strip()
        current_status = existing["status"] if existing else STATUS_QUEUED
        lease_expires = (datetime.now(timezone.utc) + timedelta(seconds=LEASE_SEC)).isoformat()
        if not acquire_lease(conn, delivery_id, self._worker_id, lease_expires):
            raise RuntimeError(
                f"delivery {delivery_id} is leased by another worker — refusing to "
                "risk a duplicate video_reels upload session"
            )
        if not transition(
            conn, delivery_id, current_status, STATUS_SUBMITTING, upload_account=upload_account
        ):
            raise FacebookRetryableError("Facebook account checkpoint changed; upload refused")
        handle = self._reels.start_upload()
        video_id = handle.video_id
        # Retain the ID before bytes or finish. An interrupted old upload is
        # ambiguous too, so subsequent calls reconcile it instead of writing.
        if not transition(
            conn, delivery_id, STATUS_SUBMITTING, STATUS_UPLOADED, platform_upload_id=video_id
        ):
            raise FacebookFinishUnknownError(
                "Facebook upload checkpoint changed; outcome unconfirmed"
            )
        try:
            self._reels.upload_video(handle.upload_url, video_bytes)
        except Exception:
            # The bytes broke off and finish was never sent, so this reel can
            # never publish: drop its id and the next try starts a fresh
            # upload. Kept, dispatch read it as an unknown finish and re-read
            # its status every hour for good (Day 10 reel, 2026-11-26). A
            # worker that dies here (no exception) still leaves the id.
            transition(conn, delivery_id, STATUS_UPLOADED, STATUS_QUEUED, platform_upload_id=None)
            raise
        # Commit BEFORE the irreversible finish call, including if the worker
        # dies without returning an exception. An uncertain finish is never retried.
        if not transition(conn, delivery_id, STATUS_UPLOADED, STATUS_AWAITING_FACEBOOK_RECONCILE):
            raise FacebookFinishUnknownError(
                "Facebook finish checkpoint changed; outcome unconfirmed"
            )
        try:
            result = self._reels.finish_upload(handle, payload, video_state, scheduled_publish_time)
        except Exception:
            raise FacebookFinishUnknownError(
                "Facebook finish unconfirmed; reconcile retained video ID"
            ) from None
        if not isinstance(result, dict) or result.get("success") is not True:
            raise FacebookFinishUnknownError(
                "Facebook finish unconfirmed; reconcile retained video ID"
            )
        scheduled = video_state == "SCHEDULED" and scheduled_publish_time is not None
        # Finish returning success is Facebook taking the request, not the
        # reel going live: it can still fail processing. Read it back. A
        # reel not found, failed, or (asked to publish now) not yet
        # published stays the unknown outcome ``_reconcile`` keeps reading,
        # never a published receipt. A scheduled reel only has to exist and
        # not have failed: it publishes at its slot.
        # A read that raises (a missing reel) ends the reads: only a reel
        # found still processing is read again.
        try:
            for read in range(READBACK_TRIES):
                if read:
                    _sleep(READBACK_WAIT_S)
                state = self._reels.check_video_status(video_id)
                still_processing = (
                    isinstance(state, dict)
                    and not state.get("processing_failed")
                    and not scheduled
                    and state.get("published") is not True
                )
                if not still_processing:
                    break
        except FacebookAuthBlockedError:
            raise  # a dead token: the handler pauses Facebook; the row stays unknown
        except Exception:
            state = None
        if (
            not isinstance(state, dict)
            or state.get("processing_failed")
            or not (scheduled or state.get("published") is True)
        ):
            raise FacebookFinishUnknownError(
                "Facebook finish returned but the reel does not read back published; "
                "reconcile retained video ID"
            )
        current_status = STATUS_AWAITING_FACEBOOK_RECONCILE
        post_id = video_id  # bare video id — see class docstring
        permalink = reel_permalink(video_id)
        # A scheduled reel is ACCEPTED now and published later, so
        # `platform_confirmed` ("publish call returned success --
        # seconds") would overstate the evidence by the whole length of
        # the schedule. The recorded instant is the same value handed to
        # `finish_upload`, never re-derived, so the receipt and the API
        # request body cannot disagree. `published_at` is untouched: it
        # stays the moment THIS queue handed the delivery over.
        fields = {
            "platform_post_id": post_id,
            "permalink": permalink,
            "published_at_source": PLATFORM_SCHEDULED if scheduled else PLATFORM_CONFIRMED,
            # WHERE it landed. `self._page_id` is the value this
            # adapter published against, taken from the brand's
            # credentials at construction -- recorded here rather than
            # re-read later, because credentials can be rotated or
            # corrected and a derived value would rewrite history to
            # agree with the present configuration.
            "destination_account": upload_account,
        }
        if scheduled:
            fields["platform_published_at"] = scheduled_publish_time.isoformat()
        transition(conn, delivery_id, current_status, STATUS_PUBLISHED, **fields)

        return FacebookPublishResult(video_id=post_id, permalink=permalink)

    def _reconcile(self, existing: dict, *, conn, delivery_id: int) -> FacebookPublishResult | None:
        """Poll a retained ID only; no negative/unknown answer permits a write.

        Legacy uploaded rows did not checkpoint finish, so their phase is
        ambiguous. They also enter this read-only state rather than guessing
        whether an old finish call ran. Only confirmed publication closes it.

        The one exception: a live read proving the bytes never all landed and
        publishing never began (``finish_never_ran``) means no finish ran, so
        the reel can never publish. The id is dropped (row back to queued, its
        attempt count reset) and ``None`` returned so the caller starts a fresh
        upload.
        """
        video_id = existing.get("platform_upload_id")
        if existing.get("platform_post_id"):
            return FacebookPublishResult(video_id=existing["platform_post_id"], permalink=None)
        if not video_id:
            raise FacebookFinishUnknownError(
                "Facebook finish unconfirmed; retained video ID missing"
            )
        if existing["status"] != STATUS_AWAITING_FACEBOOK_RECONCILE and not transition(
            conn, delivery_id, existing["status"], STATUS_AWAITING_FACEBOOK_RECONCILE
        ):
            raise FacebookFinishUnknownError(
                "Facebook reconciliation checkpoint changed; outcome unconfirmed"
            )
        upload_account = existing.get("upload_account")
        if not upload_account or upload_account != _account_of(self._reels):
            raise FacebookFinishUnknownError(
                "Facebook upload account unknown or changed; hold for account reconciliation"
            )
        try:
            status = self._reels.check_video_status(video_id)
        except FacebookAuthBlockedError:
            raise  # a dead token, not an unknown outcome: the handler pauses Facebook
        except Exception:
            raise FacebookFinishUnknownError(
                "Facebook status unconfirmed; retain video ID and retry the read"
            ) from None
        if (
            isinstance(status, dict)
            and status.get("published") is not True
            and status.get("finish_never_ran") is True
        ):
            # Starts over through ``restart_delivery``: the tries the reads
            # spent belong to the dead upload, not the fresh one.
            if restart_delivery(conn, delivery_id, STATUS_AWAITING_FACEBOOK_RECONCILE):
                return None
            raise FacebookFinishUnknownError(
                "Facebook reconciliation checkpoint changed; outcome unconfirmed"
            )
        if not isinstance(status, dict) or status.get("published") is not True:
            raise FacebookFinishUnknownError(
                "Facebook status unconfirmed; retain video ID and retry the read"
            )
        permalink = status.get("permalink")
        transition(
            conn,
            delivery_id,
            STATUS_AWAITING_FACEBOOK_RECONCILE,
            STATUS_PUBLISHED,
            platform_post_id=video_id,
            permalink=permalink,
            published_at_source=PLATFORM_RECONCILED,
            destination_account=upload_account,
        )
        return FacebookPublishResult(video_id=video_id, permalink=permalink)
