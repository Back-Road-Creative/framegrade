"""The platform read-backs and the visual proof behind ``post_receipt``.

Read-only, every one. Each reader answers what the platform's API says now:

- Facebook (Graph, the Page token): ``GET /{video}`` (``permalink_url``,
  ``description``, ``created_time``, ``status``, ``source``) or, for a photo post,
  ``GET /{post}`` (``permalink_url``, ``message``, ``created_time``,
  ``is_published``, ``full_picture``); ``/{id}/comments``; ``/{page}/stories``.
- Instagram (Graph): ``GET /{media}`` (``permalink``, ``caption``, ``timestamp``,
  ``media_url``, carousel ``children``); ``/{media}/comments``; ``/{ig}/stories``.
- YouTube (Data API v3): ``videos.list(part=snippet,status)`` and
  ``commentThreads.list``. YouTube returns no URL, so the link is built from the
  video id it returned (``https://youtu.be/<id>``, as the pipeline links it), only once the
  video read back as public.

Visual proof. A screenshot of each live post as the platform shows it would need a
browser opening the public post pages logged out. The base install has no browser
(Playwright is only the optional ``route-story-3d`` extra, with its own pinned
Chromium), and Facebook and Instagram put logged-out viewers of a reel behind a
login wall and bot checks, which this pipeline never signs in to or works around.
So the proof is drawn instead: the file the platform itself serves for the post
(Instagram ``media_url``, Facebook ``source``) is downloaded, a frame is taken at
:data:`FRAME_AT_S`, and each platform's overlay zone (the shared safe-zone
definition) is drawn on it. YouTube serves no file to download, and Meta omits a
video's ``media_url`` when it carries licensed audio, so those frames come from the
uploaded render once its sha256 matches the publish record's (the receipt says
which). Every image is labelled "overlay check, not a platform screenshot".

The post time read back, per Meta's and Google's reference pages (checked
2026-12-04):

- Instagram ``timestamp``: "ISO 8601-formatted creation date in UTC" (IG Media
  reference); an Instagram post is published when its container is, so this is the
  post time.
- Facebook video ``created_time``: "The time the video was initially published"
  (Video reference, v27.0). ``status.publishing_phase.publish_time`` is read first
  when Graph returns it; no reference page found documents that field, so the
  receipt names which of the two it used (``posted_at_field``).
- YouTube ``snippet.publishedAt``: "The date and time that the video was published
  ... If a video has never been published (for example, private, unlisted, or
  members-only uploads), this value reflects the creation or upload time" (videos
  resource). So it is read only once the video reads back public
  (``youtube_adapter.live_publish_time``).
"""

from __future__ import annotations

import hashlib
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit

from .post_receipt import (
    VISUAL_LABEL,
    Frame,
    LivePost,
    ReadBackError,
    _record_of,
    _utc,
    object_id,
    post_kind,
)
from .queue import is_auth_blocked

try:  # the shared definition, once fix/reel-safe-zone-stories lands
    from ..reel_safe_zone import REEL_BOTTOM_SAFE  # type: ignore[import-not-found]

    SAFE_ZONE_SOURCE = "gomoveshift.reel_safe_zone.REEL_BOTTOM_SAFE"
except ImportError:  # pragma: no cover - exercised until the shared definition lands
    # TODO(fix/reel-safe-zone-stories): use gomoveshift/reel_safe_zone.py, the shared
    # safe-zone definition that branch adds, and drop this local copy. 0.35 is the
    # bottom band feat/day-reel-text-safe-zones keeps burned text out of.
    REEL_BOTTOM_SAFE = 0.35
    SAFE_ZONE_SOURCE = "local constant (shared gomoveshift/reel_safe_zone.py not on main yet)"

#: The frame the visual proof shows, in seconds from the start.
FRAME_AT_S = 3.0
#: The most a media download may read; a reel or photo is far smaller.
MAX_MEDIA_BYTES = 300 * 1024 * 1024
MEDIA_TIMEOUT = (10, 120)
#: Each platform's overlay zone over a reel, as fractions of the frame height,
#: from the shared safe-zone definition: the bottom band the platform's caption,
#: buttons and progress bar cover.
OVERLAY_ZONES: Mapping[str, Tuple[Tuple[str, float, float], ...]] = {
    platform: (("bottom overlay", 1.0 - REEL_BOTTOM_SAFE, 1.0),)
    for platform in ("facebook", "instagram", "youtube")
}
_PANEL_HEIGHT = 960


def _https(url: Optional[str]) -> bool:
    return bool(url) and urlsplit(str(url)).scheme == "https"


def _download(session, url: str) -> bytes:
    """The file at ``url`` (an https address the platform's API just gave), capped."""
    if not _https(url):
        raise ReadBackError("the platform's media address is not https")
    response = session.get(url, stream=True, timeout=MEDIA_TIMEOUT, allow_redirects=True)
    try:
        if response.status_code != 200:
            raise ReadBackError(f"media download answered HTTP {response.status_code}")
        chunks: List[bytes] = []
        size = 0
        for chunk in response.iter_content(chunk_size=1 << 20):
            size += len(chunk)
            if size > MAX_MEDIA_BYTES:
                raise ReadBackError(f"media larger than {MAX_MEDIA_BYTES} bytes")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        response.close()


# --- Meta -------------------------------------------------------------------------


def _fb_posted_at(body: Mapping[str, Any]) -> Tuple[Optional[datetime], str]:
    status = body.get("status") if isinstance(body.get("status"), dict) else {}
    phase = status.get("publishing_phase") if isinstance(status, dict) else None
    if isinstance(phase, dict) and _utc(phase.get("publish_time")):
        return _utc(phase.get("publish_time")), "status.publishing_phase.publish_time"
    return _utc(body.get("created_time")), "created_time"


def _make_facebook_reader():
    from .facebook_adapter import _raise_for_graph_error, absolute_permalink
    from .first_comment import ForeignCommentId, _existing_graph_comment
    from .meta_story_clients import FacebookStoryClient

    class FacebookReader(FacebookStoryClient):
        """Read-only Facebook Page reads for the receipt."""

        def read_post(self, post_id: str, *, kind: str = "video") -> LivePost:
            if kind == "photo":
                fields = "id,permalink_url,message,created_time,is_published,full_picture"
            else:
                fields = "id,permalink_url,description,created_time,status,source"
            body = self._get(
                f"{self._base}/{post_id}",
                params={"fields": fields, "access_token": self._access_token},
            )
            if not isinstance(body, dict) or not body.get("id"):
                raise ReadBackError(f"Facebook returned no post {post_id}")
            if kind == "photo":
                live = body.get("is_published") is True
                posted, field = _utc(body.get("created_time")), "created_time"
                caption, media = body.get("message"), body.get("full_picture")
            else:
                status = body.get("status") if isinstance(body.get("status"), dict) else {}
                phase = status.get("publishing_phase") or {}
                live = str((phase or {}).get("publish_status") or "").lower() == "published"
                posted, field = _fb_posted_at(body)
                caption, media = body.get("description"), body.get("source")
            return LivePost(
                link=absolute_permalink(body.get("permalink_url")),
                live=live,
                posted_at=posted,
                posted_at_field=field,
                caption=caption,
                media_url=media if _https(media) else None,
                detail="" if live else "not published",
            )

        def first_comment_present(self, post_id: str, text: str, *, kind: str = "video") -> bool:
            current, _ = _existing_graph_comment(
                self._session, self._base, post_id, text, self._access_token,
                text_field="message", permission="pages_manage_engagement",
                raise_for_error=_raise_for_graph_error, own_id=self._page_id,
            )  # fmt: skip
            return any(not isinstance(cid, ForeignCommentId) for cid, _ in current)

        def fetch_media(self, url: str) -> bytes:
            return _download(self._session, url)

    return FacebookReader


def _make_instagram_reader():
    from .first_comment import ForeignCommentId, _existing_graph_comment
    from .instagram_adapter import _raise_for_graph_error
    from .meta_story_clients import InstagramStoryClient

    class InstagramReader(InstagramStoryClient):
        """Read-only Instagram reads for the receipt."""

        def read_post(self, media_id: str, *, kind: str = "video") -> LivePost:
            body = self._get(
                f"{self._base}/{media_id}",
                op="receipt_read_post",
                params={
                    "fields": "id,permalink,caption,timestamp,media_type,media_product_type,"
                    "media_url,children{media_url,media_type}"
                },
                headers=self._auth_headers,
            )
            if not isinstance(body, dict) or not body.get("id"):
                raise ReadBackError(f"Instagram returned no media {media_id}")
            media = body.get("media_url")
            if not media:
                for child in (body.get("children") or {}).get("data") or []:
                    if isinstance(child, dict) and child.get("media_url"):
                        media = child["media_url"]
                        break
            link = body.get("permalink")
            return LivePost(
                link=link,
                live=bool(link),
                posted_at=_utc(body.get("timestamp")),
                posted_at_field="timestamp",
                caption=body.get("caption"),
                media_url=media if _https(media) else None,
                detail="" if link else "no permalink: not public",
            )

        def first_comment_present(self, media_id: str, text: str, *, kind: str = "video") -> bool:
            current, _ = _existing_graph_comment(
                self._session, self._base, media_id, text, self._access_token,
                text_field="text", permission="instagram_manage_comments",
                raise_for_error=_raise_for_graph_error, own_id=self._ig_user_id,
            )  # fmt: skip
            return any(not isinstance(cid, ForeignCommentId) for cid, _ in current)

        def fetch_media(self, url: str) -> bytes:
            return _download(self._session, url)

    return InstagramReader


# --- YouTube ------------------------------------------------------------------------


class YouTubeReader:
    """Read-only YouTube reads for the receipt, through an authorised Data API client."""

    def __init__(self, service):
        self._service = service

    def read_post(self, video_id: str, *, kind: str = "video") -> LivePost:
        from .youtube_adapter import live_publish_time

        response = self._service.videos().list(part="snippet,status", id=video_id).execute() or {}
        items = list(response.get("items") or [])
        if not items:
            raise ReadBackError(f"YouTube returns no video {video_id}")
        item = items[0]
        snippet, status = item.get("snippet") or {}, item.get("status") or {}
        live_at = live_publish_time(item)
        returned = str(item.get("id") or "")
        return LivePost(
            link=f"https://youtu.be/{returned}" if live_at and returned else None,
            live=bool(live_at),
            posted_at=_utc(live_at),
            posted_at_field="snippet.publishedAt (public)" if live_at else "none: not public",
            caption=snippet.get("description"),
            title=snippet.get("title"),
            detail="" if live_at else f"privacyStatus {status.get('privacyStatus') or 'unknown'}",
        )

    def first_comment_present(self, video_id: str, text: str, *, kind: str = "video") -> bool:
        from .first_comment import ForeignCommentId
        from .youtube_comments import _scan_first_comments

        current, _ = _scan_first_comments(self._service, video_id, text)
        return any(not isinstance(cid, ForeignCommentId) for cid, _ in current)

    def read_stories(self) -> List[Dict[str, Any]]:
        return []


def build_readers(config, platforms=("facebook", "instagram", "youtube")) -> Dict[str, Any]:
    """The readers for this config's accounts. A platform whose credentials cannot
    be loaded gets a reader that fails every read, so its receipt says why (red)."""
    readers: Dict[str, Any] = {}
    try:
        credentials_dir = Path(config.seo.credentials_dir)
    except (AttributeError, TypeError) as exc:
        return {p: _Unavailable(p, exc) for p in platforms}
    meta = [p for p in platforms if p in ("facebook", "instagram")]
    if meta:
        try:
            from .meta_auth import load_meta_credentials

            credentials = load_meta_credentials(credentials_dir)
        except Exception as exc:  # noqa: BLE001 -- every Meta read reports it, red
            refused = is_auth_blocked(exc)  # said on every Meta line; never pauses (observer)
            for platform in meta:
                readers[platform] = _Unavailable(platform, exc, refused=refused)
        else:
            if "facebook" in meta:
                readers["facebook"] = _make_facebook_reader()(credentials)
            if "instagram" in meta:
                readers["instagram"] = _make_instagram_reader()(credentials)
    if "youtube" in platforms:
        try:
            from googleapiclient.discovery import build

            from ..pipeline._yt_creds import load_youtube_credentials
            from ..pipeline.drive_phases.youtube_uploader import (
                _build_credentials_obj,
                youtube_auth_refused,
            )

            creds = _build_credentials_obj(load_youtube_credentials(credentials_dir))
            service = build("youtube", "v3", credentials=creds, cache_discovery=False)
        except Exception as exc:  # noqa: BLE001 -- every YouTube read reports it, red
            refused = is_auth_blocked(exc) or youtube_auth_refused(exc)
            readers["youtube"] = _Unavailable("youtube", exc, refused=refused)
        else:
            readers["youtube"] = YouTubeReader(service)
    return readers


class _Unavailable:
    """A reader whose credentials could not be loaded: every read raises why."""

    def __init__(self, platform: str, exc: BaseException, *, refused: bool = False):
        self._why = f"{platform} credentials could not be loaded: {type(exc).__name__}: {exc}"
        self.queue_state = "auth_blocked" if refused else getattr(exc, "queue_state", None)

    def _fail(self, *args, **kwargs):
        error = ReadBackError(self._why)
        error.queue_state = self.queue_state  # a refused token is said, not retried
        raise error

    read_post = first_comment_present = read_stories = fetch_media = _fail


# --- the visual proof ---------------------------------------------------------------


def frame_from_video_bytes(data: bytes, at_s: float = FRAME_AT_S):
    """A BGR frame ``at_s`` seconds into a video given as bytes (its last frame when
    shorter), or ``None`` when it cannot be decoded."""
    import cv2

    with tempfile.TemporaryDirectory(prefix="gms-receipt-") as folder:
        path = Path(folder) / "media.mp4"
        path.write_bytes(data)
        return frame_from_video_file(path, at_s, cv2=cv2)


def frame_from_video_file(path: Path, at_s: float = FRAME_AT_S, *, cv2=None):
    if cv2 is None:
        import cv2
    capture = cv2.VideoCapture(str(path))
    try:
        if not capture.isOpened():
            return None
        capture.set(cv2.CAP_PROP_POS_MSEC, at_s * 1000.0)
        ok, frame = capture.read()
        if ok and frame is not None:
            return frame
        count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if count > 0:
            capture.set(cv2.CAP_PROP_POS_FRAMES, count - 1)
            ok, frame = capture.read()
            if ok and frame is not None:
                return frame
        return None
    finally:
        capture.release()


def image_from_bytes(data: bytes):
    import cv2
    import numpy as np

    return cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _render_frame(row: Mapping[str, Any], why: str) -> Frame:
    """The frame of the render this row uploaded, only when its sha256 still matches
    the publish record: the platform served no file of its own (``why``)."""
    record = _record_of(row)
    path = Path(record.media.path)
    source = f"the uploaded render (sha256 matches the publish record; {why})"
    if not path.is_file():
        return Frame(False, source, error=f"{why}, and the render {path} is not on disk")
    if _sha256(path) != str(record.media.sha256):
        return Frame(False, source, error=f"{why}, and the render's sha256 differs from the record")
    image = frame_from_video_file(path)
    if image is None:
        return Frame(False, source, error="the render could not be decoded")
    return Frame(True, source, image=image)


def platform_frame(conn, row: Mapping[str, Any], reader: Any, *, kind: str) -> Frame:
    """One platform's frame for the proof: the file the platform serves for the post
    (Meta), else the uploaded render matched by sha256 (YouTube serves no file; Meta
    omits a video's ``media_url``/``source`` for licensed audio). Never raises; a
    refused token is said as such."""
    platform = row["platform"]
    photo = post_kind(row) == "photo"
    try:
        if platform == "youtube":
            return _render_frame(row, "YouTube serves no file to download")
        if reader is None:
            return Frame(False, "platform media", error=f"no {platform} reader")
        post = reader.read_post(object_id(conn, row), kind="photo" if photo else "video")
        if not post.media_url:
            if photo:
                return Frame(False, "platform media", error=f"{platform} served no media address")
            return _render_frame(row, f"{platform} served no media address for the video")
        data = reader.fetch_media(post.media_url)
        image = image_from_bytes(data) if photo else frame_from_video_bytes(data)
        field_name = (
            "media_url" if platform == "instagram" else ("full_picture" if photo else "source")
        )
        source = f"the file {platform} serves for the post ({field_name})"
        if image is None:
            return Frame(False, source, error="the media could not be decoded")
        return Frame(True, source, image=image)
    except Exception as exc:  # noqa: BLE001 -- no frame for this platform: said, red
        why = "access token refused" if is_auth_blocked(exc) else "read failed"
        return Frame(False, "platform media", error=f"{why}: {type(exc).__name__}: {exc}")


def text_safe_box(width: int, height: int) -> Optional[Tuple[int, int, int, int]]:
    """The box burned text must stay inside, ``(left, top, right, bottom)``, from the
    day reels' own definition (``day_reels.safe_zone``, #794) once it is there."""
    try:
        from .day_reels import safe_zone  # type: ignore[attr-defined]
    except ImportError:
        return None
    return tuple(safe_zone(width, height))  # type: ignore[return-value]


def draw_panel(image, platform: str, *, zones: bool, frame_note: str):
    """``image`` scaled to the panel height with the platform's overlay zones and labels."""
    import cv2

    height, width = image.shape[:2]
    scale = _PANEL_HEIGHT / float(height)
    panel = cv2.resize(image, (max(1, int(width * scale)), _PANEL_HEIGHT))
    h, w = panel.shape[:2]
    if zones:
        overlay = panel.copy()
        for label, top, bottom in OVERLAY_ZONES.get(platform, ()):
            y0, y1 = int(h * top), int(h * bottom)
            cv2.rectangle(overlay, (0, y0), (w - 1, y1 - 1), (0, 0, 255), thickness=-1)
            cv2.line(panel, (0, y0), (w - 1, y0), (0, 0, 255), 3)
            cv2.putText(
                panel, f"{platform} {label} ({bottom - top:.0%})", (8, max(20, y0 - 10)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2, cv2.LINE_AA,
            )  # fmt: skip
        panel = cv2.addWeighted(overlay, 0.25, panel, 0.75, 0)
        box = text_safe_box(w, h)
        if box is not None:
            left, top, right, bottom = box
            cv2.rectangle(panel, (left, top), (right, bottom), (0, 200, 0), 2)
            cv2.putText(
                panel, "text safe zone", (left + 6, top + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                (0, 200, 0), 2, cv2.LINE_AA,
            )  # fmt: skip
    cv2.rectangle(panel, (0, 0), (w - 1, 34), (0, 0, 0), thickness=-1)
    cv2.putText(
        panel, f"{platform.upper()}  {frame_note}", (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
        (255, 255, 255), 1, cv2.LINE_AA,
    )  # fmt: skip
    return panel


def _missing_panel(platform: str, why: str):
    import cv2
    import numpy as np

    panel = np.full((_PANEL_HEIGHT, 540, 3), 40, dtype=np.uint8)
    cv2.putText(
        panel, f"{platform.upper()}: NO FRAME", (16, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.9,
        (0, 0, 255), 2, cv2.LINE_AA,
    )  # fmt: skip
    for n, start in enumerate(range(0, min(len(why), 240), 40)):
        cv2.putText(
            panel, why[start : start + 40], (16, 110 + 30 * n), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
            (255, 255, 255), 1, cv2.LINE_AA,
        )  # fmt: skip
    return panel


def compose(panels: List[Any], title: str):
    """The panels side by side under a banner that says what the picture is."""
    import cv2
    import numpy as np

    gap = 12
    width = sum(p.shape[1] for p in panels) + gap * (len(panels) + 1)
    canvas = np.full((_PANEL_HEIGHT + 90, width, 3), 255, dtype=np.uint8)
    cv2.rectangle(canvas, (0, 0), (width - 1, 70), (0, 0, 160), thickness=-1)
    cv2.putText(
        canvas, VISUAL_LABEL.upper(), (gap, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.9,
        (255, 255, 255), 2, cv2.LINE_AA,
    )  # fmt: skip
    cv2.putText(
        canvas, title[:120], (gap, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1,
        cv2.LINE_AA,
    )  # fmt: skip
    x = gap
    for panel in panels:
        canvas[80 : 80 + panel.shape[0], x : x + panel.shape[1]] = panel
        x += panel.shape[1] + gap
    return canvas


def draw_visual(
    conn,
    receipt: Mapping[str, Any],
    rows: Mapping[str, Mapping[str, Any]],
    *,
    readers: Mapping[str, Any],
    out_path: Optional[Path],
    kind: str,
    frame_for=platform_frame,
) -> Dict[str, Any]:
    """Draw the item's overlay check to ``out_path``: one panel per posted platform.
    ``ok`` only when every posted platform gave a frame and the PNG was written."""
    import cv2

    zones = kind != "photo_post"
    frames: Dict[str, Any] = {}
    panels = []
    for platform in ("facebook", "instagram", "youtube"):
        row = rows.get(platform)
        if row is None or row.get("status") != "published":
            continue
        frame = frame_for(conn, row, readers.get(platform), kind=kind)
        frames[platform] = {"ok": frame.ok, "source": frame.source, "error": frame.error or None}
        if frame.ok:
            note = f"frame at {FRAME_AT_S:.0f} s" if zones else "the photo as served"
            if frame.source.startswith("the uploaded render"):
                note += ", from the uploaded render"
            panels.append(draw_panel(frame.image, platform, zones=zones, frame_note=note))
        else:
            panels.append(_missing_panel(platform, frame.error))
    result: Dict[str, Any] = {
        "ok": False,
        "label": VISUAL_LABEL,
        "path": None,
        "frames": frames,
        "frame_at_s": FRAME_AT_S if zones else None,
        "safe_zone": {
            "bottom": REEL_BOTTOM_SAFE,
            "definition": SAFE_ZONE_SOURCE,
            "text_box": "day_reels.safe_zone" if text_safe_box(1080, 1920) else None,
        }
        if zones
        else None,
        "why_not_a_screenshot": (
            "no browser in the base install, and Facebook and Instagram show logged-out "
            "viewers a login wall and bot checks; the pipeline never signs in or works "
            "around them"
        ),
    }
    if not panels:
        result["error"] = "no posted platform to draw"
        return result
    if out_path is None:
        result["error"] = "no place to write the picture"
        return result
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    title = f"{receipt['item']} ({receipt['kind']}): drawn from the files the platforms serve"
    if not cv2.imwrite(str(out_path), compose(panels, title)):
        result["error"] = f"could not write {out_path}"
        return result
    result["path"] = str(out_path)
    failed = [p for p, f in frames.items() if not f["ok"]]
    result["ok"] = not failed
    if failed:
        result["error"] = "; ".join(f"{p}: {frames[p]['error']}" for p in failed)
    return result
