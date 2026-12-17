"""Instagram photo and carousel client for an approved post: explicit unknowns only.

Instagram builds a photo post from containers. Only ``media_publish`` makes
anything public:

1. ``POST {ig}/media`` with ``image_url`` makes a container (one per photo,
   ``is_carousel_item=true`` for a carousel, then a ``CAROUSEL`` parent). A
   container is private and expires on its own, so a lost answer here costs
   nothing: the delivery simply makes a new one.
2. ``POST {ig}/media_publish`` with the container id publishes. A lost answer
   here is a real unknown, raised as ``InstagramPublishUnknownError``.

Instagram fetches each ``image_url`` itself, so the delivery checks the bytes at
every URL against the approved hashes before any container is made. The
transport mirrors ``FacebookPagePhotoClient``: no retries, no redirects, the
token only in a header, and no platform text in any exception.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, TypeGuard
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter

from ..instagram_hashtags import assert_instagram_hashtags_within_cap
from .facebook_adapter import _AUTH_ERROR_CODES, _AUTH_ERROR_SUBCODES
from .meta_auth import DEFAULT_GRAPH_VERSION
from .meta_graph import graph_base_url
from .meta_status import NO_STATUS, MetaStatus, read_status, with_status
from .photo_alt import MAX_ALT

_ID = re.compile(r"[0-9]+")
_VERSION = re.compile(r"v[0-9]+\.[0-9]+")
CAPTION_LIMIT = 2200
CAROUSEL_MAX = 10
RECENT_LIMIT = 25


def is_https_url(value: object) -> TypeGuard[str]:
    """An https address with a host and a path, and no spaces."""
    if not isinstance(value, str) or any(c.isspace() for c in value):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname) and parts.path.startswith("/")


def _with_alt(fields: dict, alt_text: str) -> dict:
    """``alt_text`` on an image container (cut to 200 characters), only when not empty."""
    alt = " ".join(alt_text.split())[:MAX_ALT] if isinstance(alt_text, str) else ""
    return {**fields, "alt_text": alt} if alt else fields


def _matches(value: object, pattern: re.Pattern[str]) -> TypeGuard[str]:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


class InstagramContainerError(Exception):
    """A container could not be made or read. Nothing is public; safe to retry."""

    queue_state = "retry"

    def __init__(self, account_id: str):
        super().__init__(f"Instagram container not ready for account {account_id}")


class InstagramContainerAuthBlockedError(InstagramContainerError):
    queue_state = "auth_blocked"


class InstagramPublishUnknownError(Exception):
    """``media_publish`` started and gave no trustworthy answer: never repeat it."""

    queue_state = "unknown"

    def __init__(self, account_id: str):
        super().__init__(f"Instagram publish outcome unknown for account {account_id}")


class InstagramPublishAuthBlockedError(InstagramPublishUnknownError):
    queue_state = "auth_blocked"


class InstagramReadUnknownError(Exception):
    queue_state = "unknown"

    def __init__(self, account_id: str):
        super().__init__(f"Instagram media read unconfirmed for account {account_id}")


class InstagramReadAuthBlockedError(InstagramReadUnknownError):
    queue_state = "auth_blocked"


@dataclass(frozen=True, slots=True)
class InstagramMedia:
    media_id: str
    account_id: str
    permalink: str
    caption: str
    timestamp: str


class _UnconfirmedError(Exception):
    """Carries only Meta's HTTP status and Graph error code (:class:`MetaStatus`)."""

    def __init__(self, status: MetaStatus = NO_STATUS):
        super().__init__()
        self.status = status


class _RefusedError(_UnconfirmedError):
    pass


def _token_refused(response: requests.Response) -> bool:
    if response.status_code == 401:
        return True
    try:
        error = response.json().get("error") or {}
    except Exception:  # noqa: BLE001 -- an unreadable body names no refusal
        return False
    return error.get("code") in _AUTH_ERROR_CODES or (
        error.get("error_subcode") in _AUTH_ERROR_SUBCODES
    )


class InstagramPhotoClient:
    """Containers, publish and read-back for one Instagram professional account.

    Credentials come from the SOPS Meta loader (``ig_user_id`` and the Page
    token). An injected session is a trusted test seam only.
    """

    def __init__(
        self, credentials: Mapping[str, Any], *, session: requests.Session | None = None
    ) -> None:
        account = credentials.get("ig_user_id")
        token = credentials.get("page_access_token")
        version = credentials.get("graph_version") or DEFAULT_GRAPH_VERSION
        if not _matches(account, _ID):
            raise ValueError("Instagram user ID must be an ASCII numeric string")
        if not isinstance(token, str) or not token.strip():
            raise ValueError("A Page access token is required")
        if not _matches(version, _VERSION):
            raise ValueError("Graph version must have the form vN.N")
        self._account: str = account
        self._token = token
        self._base = graph_base_url(version)
        self._session = session if session is not None else requests.Session()
        self._session.trust_env = False
        self._session.mount("https://", HTTPAdapter(max_retries=0))

    @property
    def account_id(self) -> str:
        return self._account

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._session.request(
                method,
                f"{self._base}/{path}",
                headers={"Authorization": f"Bearer {self._token}"},
                allow_redirects=False,
                timeout=(10, 60),
                **kwargs,
            )
        except Exception:  # noqa: BLE001 -- transport errors carry the request
            raise _UnconfirmedError from None
        if response.status_code != 200:
            refusal = _RefusedError if _token_refused(response) else _UnconfirmedError
            raise refusal(read_status(response))
        try:
            body = response.json()
        except Exception:  # noqa: BLE001
            raise _UnconfirmedError from None
        if not isinstance(body, dict) or "error" in body:
            raise _UnconfirmedError(read_status(response))
        return body

    def _container(self, data: dict[str, str]) -> str:
        try:
            body = self._request("POST", f"{self._account}/media", data=data)
        except _RefusedError as exc:
            raise with_status(
                InstagramContainerAuthBlockedError(self._account), exc.status
            ) from None
        except _UnconfirmedError as exc:
            raise with_status(InstagramContainerError(self._account), exc.status) from None
        container = body.get("id")
        if not _matches(container, _ID):
            raise InstagramContainerError(self._account)
        return container

    @staticmethod
    def _url(image_url: str) -> str:
        if not is_https_url(image_url):
            raise ValueError("an https image URL is required")
        return image_url

    def create_photo_container(self, image_url: str, caption: str, alt_text: str = "") -> str:
        if not isinstance(caption, str) or len(caption) > CAPTION_LIMIT:
            raise ValueError("caption must be text of at most 2200 characters")
        assert_instagram_hashtags_within_cap(caption, where="instagram photo caption")
        fields = {"image_url": self._url(image_url), "caption": caption}
        return self._container(_with_alt(fields, alt_text))

    def create_carousel_item(self, image_url: str, alt_text: str = "") -> str:
        fields = {"image_url": self._url(image_url), "is_carousel_item": "true"}
        return self._container(_with_alt(fields, alt_text))

    def create_carousel(self, children: list[str], caption: str) -> str:
        if (
            not 2 <= len(children) <= CAROUSEL_MAX
            or len(set(children)) != len(children)
            or not all(_matches(c, _ID) for c in children)
        ):
            raise ValueError("a carousel takes 2 to 10 distinct numeric container ids")
        if not isinstance(caption, str) or len(caption) > CAPTION_LIMIT:
            raise ValueError("caption must be text of at most 2200 characters")
        assert_instagram_hashtags_within_cap(caption, where="instagram carousel caption")
        return self._container(
            {"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption}
        )

    def container_status(self, container_id: str) -> str:
        """``FINISHED``, ``IN_PROGRESS``, ``ERROR``, ``EXPIRED`` or ``PUBLISHED``."""
        if not _matches(container_id, _ID):
            raise ValueError("container id must be numeric")
        try:
            body = self._request("GET", container_id, params={"fields": "id,status_code"})
        except _RefusedError as exc:
            raise with_status(
                InstagramContainerAuthBlockedError(self._account), exc.status
            ) from None
        except _UnconfirmedError as exc:
            raise with_status(InstagramContainerError(self._account), exc.status) from None
        status = body.get("status_code")
        if body.get("id") != container_id or not isinstance(status, str):
            raise InstagramContainerError(self._account)
        return status

    def quota_left(self) -> bool:
        """Fresh read of the 24-hour publishing limit; unknown counts as none left."""
        try:
            body = self._request(
                "GET",
                f"{self._account}/content_publishing_limit",
                params={"fields": "quota_usage,config"},
            )
        except _RefusedError as exc:
            raise with_status(
                InstagramContainerAuthBlockedError(self._account), exc.status
            ) from None
        except _UnconfirmedError:
            return False
        entries = body.get("data") or []
        if not entries or not isinstance(entries[0], dict):
            return False
        used = entries[0].get("quota_usage")
        total = (entries[0].get("config") or {}).get("quota_total")
        return type(used) is int and type(total) is int and used < total

    def publish(self, container_id: str) -> str:
        """The one public write. Any unclear answer is an unknown, never retried here."""
        if not _matches(container_id, _ID):
            raise ValueError("container id must be numeric")
        try:
            body = self._request(
                "POST", f"{self._account}/media_publish", data={"creation_id": container_id}
            )
        except _RefusedError as exc:
            raise with_status(InstagramPublishAuthBlockedError(self._account), exc.status) from None
        except _UnconfirmedError as exc:
            raise with_status(InstagramPublishUnknownError(self._account), exc.status) from None
        media = body.get("id")
        if not _matches(media, _ID):
            raise InstagramPublishUnknownError(self._account)
        return media

    def _media(self, body: Mapping[str, Any]) -> InstagramMedia:
        owner = (body.get("owner") or {}).get("id")
        permalink = body.get("permalink")
        media = InstagramMedia(
            media_id=body.get("id"),
            account_id=owner if owner is not None else self._account,
            permalink=permalink,
            caption=body.get("caption") or "",
            timestamp=body.get("timestamp"),
        )
        if (
            not _matches(media.media_id, _ID)
            or media.account_id != self._account
            or not isinstance(permalink, str)
            or not permalink.startswith("https://www.instagram.com/")
            or not isinstance(media.timestamp, str)
        ):
            raise InstagramReadUnknownError(self._account)
        return media

    def read_media(self, media_id: str) -> InstagramMedia:
        if not _matches(media_id, _ID):
            raise ValueError("media id must be numeric")
        try:
            body = self._request(
                "GET", media_id, params={"fields": "id,owner,permalink,caption,timestamp"}
            )
        except _RefusedError as exc:
            raise with_status(InstagramReadAuthBlockedError(self._account), exc.status) from None
        except _UnconfirmedError as exc:
            raise with_status(InstagramReadUnknownError(self._account), exc.status) from None
        if body.get("id") != media_id:
            raise InstagramReadUnknownError(self._account)
        return self._media(body)

    def recent_media(self) -> list[InstagramMedia]:
        """The account's newest posts, to find one whose publish answer was lost."""
        try:
            body = self._request(
                "GET",
                f"{self._account}/media",
                params={"fields": "id,permalink,caption,timestamp", "limit": str(RECENT_LIMIT)},
            )
        except _RefusedError as exc:
            raise with_status(InstagramReadAuthBlockedError(self._account), exc.status) from None
        except _UnconfirmedError as exc:
            raise with_status(InstagramReadUnknownError(self._account), exc.status) from None
        items = body.get("data")
        if not isinstance(items, list):
            raise InstagramReadUnknownError(self._account)
        return [self._media(item) for item in items if isinstance(item, dict)]
