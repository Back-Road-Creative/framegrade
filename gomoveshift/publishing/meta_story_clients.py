"""The Graph story clients :mod:`meta_surfaces` posts and reads through.

- Facebook Page stories: ``POST /{page}/photo_stories`` (an unpublished
  ``/{page}/photos`` upload first: by the photo's public ``url``, or, for a photo
  with none (a Picker photo), its approved bytes as a multipart ``source``), ``POST /{page}/video_stories`` (start,
  upload to rupload, finish), ``GET /{page}/stories``; pages_manage_posts,
  pages_read_engagement, pages_show_list. ``GET /{photo}?fields=images``: a
  confirmed Page photo's stored copies, for the Instagram story of a photo posted
  to the Facebook feed alone (``meta_surfaces.CopiedPhotoStory``).
- Instagram stories: a ``media_type=STORIES`` container, its status, then
  ``media_publish`` (the publishing limit checked first); ``GET /{ig}/stories``;
  instagram_basic, instagram_content_publish.

Each story has exactly one publish call (``photo_stories``, a video story's
``finish``, ``media_publish``), made through ``meta_surfaces.publish_call``: its
failure is ``StoryPublishUnknownError`` (unconfirmed, settled by reading the
account). Every request before it fails as ``StoryNotSentError`` (nothing public;
a rate limit carries Meta's wait), so a pre-publish failure is never taken for a
sent story (``tests/test_story_publish_boundary.py`` fails each request in turn).
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from gomoveshift.publishing.facebook_adapter import FacebookReelsAdapter
from gomoveshift.publishing.instagram_adapter import (
    InstagramPublishingLimitError,
    InstagramReelsAdapter,
)
from gomoveshift.publishing.meta_surfaces import (
    Content,
    StoryContainerPublishedError,
    StoryNotSentError,
    StoryPendingError,
    StoryPublishUnknownError,
    _when,
    facebook_cdn_image,
    publish_call,
    story_not_sent,
)
from gomoveshift.publishing.queue import is_auth_blocked

#: Page stories API: "a video story can't exceed 60 seconds", at least 3.
FB_VIDEO_STORY_SECONDS = (3.0, 60.0)
#: Page stories API and ``/{page}/photos``: "Files can not exceed 10MB".
FB_PHOTO_STORY_MAX_BYTES = 10 * 1024 * 1024


def _story_photo(content: Content) -> bytes:
    """The approved photo's bytes for a Facebook story uploaded from its file, read
    before any request. No file or no approved sha256, bytes that no longer match
    it, not a JPEG, or over 10 MB is refused for good; a read that fails sends
    nothing and is asked again."""
    if not content.image_path:
        raise StoryNotSentError(
            "photo story needs the photo's public address or its approved file", permanent=True
        )
    if not content.image_sha256:
        raise StoryNotSentError("photo story needs the approved photo's sha256", permanent=True)
    try:
        data = Path(content.image_path).read_bytes()
    except OSError as exc:
        raise StoryNotSentError(f"photo file unreadable: {exc}") from exc
    if hashlib.sha256(data).hexdigest() != content.image_sha256:
        raise StoryNotSentError("photo file no longer matches the approved photo", permanent=True)
    if not (data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")):
        raise StoryNotSentError("photo story file is not a JPEG", permanent=True)
    if len(data) > FB_PHOTO_STORY_MAX_BYTES:
        raise StoryNotSentError(
            f"photo is {len(data)} bytes; Facebook photo stories take at most "
            f"{FB_PHOTO_STORY_MAX_BYTES}",
            permanent=True,
        )
    return data


def _story_video(content: Content) -> bytes:
    """The reel's bytes for its video story, read before any request: no file is
    refused for good, as is one that no longer matches the approved reel
    (``video_sha256``); a read that fails sends nothing and is asked again."""
    if not content.video_path:
        raise StoryNotSentError("video story needs the reel's video file", permanent=True)
    try:
        data = Path(content.video_path).read_bytes()
    except OSError as exc:
        raise StoryNotSentError(f"reel video file unreadable: {exc}") from exc
    if content.video_sha256 and hashlib.sha256(data).hexdigest() != content.video_sha256:
        raise StoryNotSentError(
            "reel video file no longer matches the approved reel", permanent=True
        )
    return data


def _attached(row: Dict[str, Any]) -> str:
    """The id of the media a Page feed post attaches (a reel's video id), or ""."""
    for item in (row.get("attachments") or {}).get("data") or []:
        target = (item or {}).get("target") or {}
        if target.get("id"):
            return str(target["id"])
    return ""


class FacebookStoryClient(FacebookReelsAdapter):
    """Page stories: ``/{page}/photo_stories`` and ``/{page}/video_stories``
    (pages_manage_posts, pages_read_engagement, pages_show_list), and the reads
    the never-twice check needs."""

    def read_stories(self) -> List[Dict[str, Any]]:
        body = self._get(
            f"{self._base}/{self._page_id}/stories",
            params={
                "fields": "post_id,status,creation_time,media_type,media_id",
                "access_token": self._access_token,
            },
        )
        rows = []
        for row in body.get("data") or []:
            created = row.get("creation_time")
            when = (
                datetime.fromtimestamp(int(created), timezone.utc)
                if str(created).isdigit()
                else _when(created)
            )
            rows.append(
                dict(
                    id=str(row.get("post_id") or ""),
                    created=when,
                    media_id=str(row.get("media_id") or ""),
                )
            )
        return rows

    def read_feed(self, kind: str) -> List[Dict[str, Any]]:
        """Photos: ``/{page}/posts``. Reels: ``/{page}/video_reels`` and ``/posts``
        (where an Instagram reel shared to the Page lands is not documented)."""
        # A reel's Page-feed entry attaches the reel: ``media_id`` names it, so the
        # never-twice check knows that entry for the pipeline's own post.
        edges = [("posts", "id,message,created_time,attachments{target{id}}", "message")]
        if kind == "video":
            edges.insert(0, ("video_reels", "id,description,created_time", "description"))
        rows = []
        for edge, fields, text in edges:
            body = self._get(
                f"{self._base}/{self._page_id}/{edge}",
                params={"fields": fields, "limit": 25, "access_token": self._access_token},
            )
            for row in body.get("data") or []:
                rows.append(
                    dict(
                        id=str(row.get("id") or ""),
                        created=_when(row.get("created_time")),
                        text=row.get(text) or "",
                        media_id=_attached(row),
                    )
                )
        return rows

    def publish_story(self, content: Content) -> str:
        if content.kind == "photo":
            photo = self._unpublished_photo(content)
            body = publish_call(
                lambda: self._post(
                    f"{self._base}/{self._page_id}/photo_stories",
                    data={"photo_id": str(photo["id"]), "access_token": self._access_token},
                ),
                "Facebook photo story publish",
            )
        else:
            low, high = FB_VIDEO_STORY_SECONDS
            seconds = content.video_seconds
            if seconds is None or not low <= seconds <= high:
                raise StoryNotSentError(
                    f"Facebook video stories run {low:.0f} to {high:.0f} s; this reel is "
                    f"{seconds if seconds is not None else 'of unknown length'} s",
                    permanent=True,
                )
            data = _story_video(content)
            try:
                start = self._post(
                    f"{self._base}/{self._page_id}/video_stories",
                    data={"upload_phase": "start", "access_token": self._access_token},
                )
                self.upload_video(start["upload_url"], data)
            except Exception as exc:  # noqa: BLE001 -- an upload session is no story
                if is_auth_blocked(exc):
                    raise
                raise story_not_sent("video story upload failed", exc) from exc
            body = publish_call(
                lambda: self._post(
                    f"{self._base}/{self._page_id}/video_stories",
                    data={
                        "upload_phase": "finish",
                        "video_id": str(start["video_id"]),
                        "access_token": self._access_token,
                    },
                ),
                "Facebook video story publish",
            )
        if not isinstance(body, dict) or body.get("success") is False or not body.get("post_id"):
            raise StoryPublishUnknownError("Facebook story publish answered without a post id")
        return str(body["post_id"])

    def photo_image_url(self, photo_id: str) -> str:
        """The public address of a Page photo's largest stored copy (Graph Photo
        ``images``: "The different stored representations of the photo"), on
        Facebook's CDN or refused for good (:func:`facebook_cdn_image`). A read that
        fails is "not sent"; a refused token is raised as it is."""
        if not str(photo_id).isdigit():
            raise StoryNotSentError("no Facebook photo id to read its copy from", permanent=True)
        try:
            body = self._get(
                f"{self._base}/{photo_id}",
                params={"fields": "images", "access_token": self._access_token},
            )
        except Exception as exc:  # noqa: BLE001
            if is_auth_blocked(exc):
                raise
            raise story_not_sent("Facebook photo's copy not read", exc) from exc
        return facebook_cdn_image(body.get("images"))

    def _unpublished_photo(self, content: Content) -> Dict[str, Any]:
        """The story's photo, uploaded unpublished (``published=false``): by its public
        address when it has one, else its approved bytes as a multipart ``source``
        (a Picker photo, which has no public host). An unpublished photo is no story
        and nothing public: a failure here sent nothing (Meta deletes an unpublished
        photo not used within 24 h). A byte upload is not asked again in the same
        pass; the next pass reads the surface first."""
        if content.image_url:
            fields: Dict[str, Any] = dict(data={"url": content.image_url})
            again_now = True
        else:
            data = _story_photo(content)
            fields = dict(data={}, files={"source": ("photo.jpg", data, "image/jpeg")})
            again_now = False
        fields["data"].update(published="false", access_token=self._access_token)
        try:
            photo = self._post(f"{self._base}/{self._page_id}/photos", **fields)
        except Exception as exc:  # noqa: BLE001
            if is_auth_blocked(exc):
                raise
            raise story_not_sent(
                "unpublished photo upload failed", exc, again_now=again_now
            ) from exc
        if not str(photo.get("id") or "").isdigit():
            raise StoryNotSentError(
                "unpublished photo upload answered without a photo id", again_now=again_now
            )
        return photo


class InstagramStoryClient(InstagramReelsAdapter):
    """Instagram stories through the container flow (``media_type=STORIES``,
    then ``media_publish``; instagram_basic, instagram_content_publish)."""

    def read_stories(self) -> List[Dict[str, Any]]:
        body = self._get(
            f"{self._base}/{self._ig_user_id}/stories",
            op="read_stories",
            params={"fields": "id,timestamp,media_product_type"},
            headers=self._auth_headers,
        )
        return [
            dict(id=str(r.get("id") or ""), created=_when(r.get("timestamp")))
            for r in body.get("data") or []
        ]

    def read_feed(self, kind: str) -> List[Dict[str, Any]]:
        return [
            dict(
                id=str(r.get("id") or ""),
                created=_when(r.get("timestamp")),
                text=r.get("caption") or "",
            )
            for r in self.list_recent_media(limit=25)
            if r.get("media_product_type") != "STORY"
        ]

    def start_story(self, content: Content) -> str:
        """Create the container (and upload a video); nothing is public yet."""
        try:
            if content.kind == "photo":
                if not content.image_url:
                    raise StoryNotSentError(
                        "photo story needs the photo's public address", permanent=True
                    )
                body = self._post(
                    f"{self._base}/{self._ig_user_id}/media",
                    op="create_story_container",
                    data={
                        "media_type": "STORIES",
                        "image_url": content.image_url,
                        "access_token": self._access_token,
                    },
                )
                return str(body["id"])
            data = _story_video(content)
            body = self._post(
                f"{self._base}/{self._ig_user_id}/media",
                op="create_story_container",
                data={
                    "media_type": "STORIES",
                    "upload_type": "resumable",
                    "access_token": self._access_token,
                },
            )
            self.upload_video(body["uri"], data)
            return str(body["id"])
        except StoryNotSentError:
            raise
        except Exception as exc:  # noqa: BLE001 -- a container is never public by itself
            if is_auth_blocked(exc):
                raise
            raise story_not_sent("story container not created", exc) from exc

    def finish_story(self, container_id: str) -> str:
        """The container's status, the publishing quota, then ``media_publish``.
        A failed status or quota read (a rate limit included; 2026-12-06, the cows
        reel's story: error #4 at the status read, before ``media_publish``) is not
        sent and keeps the container, read again after a backoff. A ``PUBLISHED``
        container is its story (a lost ``media_publish`` answer settles here): raised as
        :class:`StoryContainerPublishedError`, never published again; the caller finds the
        story's own id on the account."""
        try:
            status = self.check_container_status(container_id)
        except Exception as exc:  # noqa: BLE001 -- a read: nothing is published
            if is_auth_blocked(exc):
                raise
            raise story_not_sent(
                f"story container {container_id} status not read", exc, keep_container=True
            ) from exc
        code = status.get("status_code")
        if code == "PUBLISHED":  # its story is live; the status names the container only
            raise StoryContainerPublishedError(container_id)
        if code in ("IN_PROGRESS", None):
            raise StoryPendingError(container_id)
        if code in ("ERROR", "EXPIRED"):
            raise StoryNotSentError(
                f"story container {container_id} {code}: {status.get('status') or ''}".strip()
            )
        try:
            self._check_publishing_limit()
        except InstagramPublishingLimitError as exc:
            raise story_not_sent("", exc, keep_container=True, rate_limited=True) from exc
        except Exception as exc:  # noqa: BLE001 -- a read: nothing is published
            if is_auth_blocked(exc):
                raise
            raise story_not_sent("publishing limit not read", exc, keep_container=True) from exc
        body = publish_call(
            lambda: self._post(
                f"{self._base}/{self._ig_user_id}/media_publish",
                op="publish_story",
                data={"creation_id": container_id, "access_token": self._access_token},
            ),
            "Instagram story publish",
        )
        if not isinstance(body, dict) or not body.get("id"):
            raise StoryPublishUnknownError("Instagram story publish answered without a media id")
        return str(body["id"])


def story_client(platform: str, credentials_dir: Path) -> Any:
    """The story client for ``platform`` (``facebook`` or ``instagram``), built
    from the Meta credentials in ``credentials_dir``."""
    from gomoveshift.publishing.meta_auth import load_meta_credentials

    maker = {"facebook": FacebookStoryClient, "instagram": InstagramStoryClient}[platform]
    return maker(load_meta_credentials(Path(credentials_dir)))
