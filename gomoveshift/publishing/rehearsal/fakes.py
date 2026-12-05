"""Recording fakes for the network calls a post makes, and nothing above them.

Every Meta client in this package (the reel adapters, the story clients, the
comment helpers) talks to Graph through a ``requests``-style session; YouTube's
through a ``googleapiclient`` service. A rehearsal swaps exactly those two
transports: :class:`FakeGraph` answers ``graph.facebook.com`` and
``rupload.facebook.com`` the way Graph does (ids, upload URLs, container status,
the publishing limit, comments, stories) and :class:`FakeYouTube` answers the Data
API calls. Everything above them -- leases, transitions, the gates, the error
classifiers, the retry rules -- is the real code. Each fake writes down what the
platform would have received (:class:`Sent`: the media's sha256, the words, the
surface, the simulated time) and can be told to fail one call (:class:`Fault`), which
is how the drills inject a rate limit or an upload error.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union
from urllib.parse import parse_qs, urlsplit

GRAPH_HOST = "graph.facebook.com"
RUPLOAD_HOST = "rupload.facebook.com"
#: The ids the fakes publish as. Never a real account: nothing here can reach one.
FAKE_PAGE_ID = "1000000000000001"
FAKE_IG_USER_ID = "17800000000000001"
FAKE_CHANNEL_ID = "UCrehearsal0000000000000"


def _now() -> datetime:
    """The clock the code under rehearsal sees (the sandbox freezes it)."""
    return datetime.now(timezone.utc)


def sha256_of(data: Any) -> str:
    """The sha256 of a request body: bytes, or the stream a byte upload is sent as
    (``meta_graph.graph_post`` wraps it in ``io.BytesIO``)."""
    if hasattr(data, "read"):
        data = data.read()
    return hashlib.sha256(bytes(data)).hexdigest()


@dataclass
class Sent:
    """One thing a platform would have received and made public."""

    platform: str
    surface: str  # reel | story | comment
    at: str
    target: str = ""
    media_sha256: str = ""
    caption: str = ""
    detail: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Fault:
    """Fail the next ``times`` calls named ``op`` (``facebook.reel_finish``,
    ``instagram.publish``, ``youtube.insert``, ...). ``answer`` is a Graph error
    ``(http status, body)`` or an exception to raise from the transport."""

    op: str
    answer: Union[Tuple[int, Dict[str, Any]], BaseException]
    times: int = 1
    hits: int = 0


class Recorder:
    """What the fakes saw: every request (reads too) and every :class:`Sent`."""

    def __init__(self) -> None:
        self.sent: List[Sent] = []
        self.calls: List[Dict[str, Any]] = []
        self.faults: List[Fault] = []
        self.injected: List[Dict[str, Any]] = []

    def call(self, platform: str, op: str, **detail: Any) -> None:
        self.calls.append({"platform": platform, "op": op, "at": _now().isoformat(), **detail})

    def send(self, platform: str, surface: str, **fields: Any) -> Sent:
        sent = Sent(platform=platform, surface=surface, at=_now().isoformat(), **fields)
        self.sent.append(sent)
        return sent

    def fault_for(self, op: str) -> Optional[Fault]:
        for fault in self.faults:
            if fault.op == op and fault.hits < fault.times:
                fault.hits += 1
                self.injected.append({"op": op, "at": _now().isoformat()})
                return fault
        return None


# --- Graph ---------------------------------------------------------------------------


class FakeResponse:
    """The parts of ``requests.Response`` the Graph clients read."""

    def __init__(self, status_code: int, body: Any) -> None:
        self.status_code = status_code
        self._body = body
        self.text = json.dumps(body)
        self.headers: Dict[str, str] = {"content-type": "application/json"}
        self.ok = status_code < 400
        self.reason = "OK" if self.ok else "Error"

    def json(self) -> Any:
        return self._body

    def raise_for_status(self) -> None:
        if not self.ok:
            import requests

            raise requests.HTTPError(f"{self.status_code} {self.text}", response=self)


def _form(data: Any) -> Dict[str, str]:
    if isinstance(data, dict):
        return {str(k): str(v) for k, v in data.items()}
    if isinstance(data, (str, bytes)):
        try:
            text = data.decode() if isinstance(data, bytes) else data
            return {k: v[0] for k, v in parse_qs(text).items()}
        except (UnicodeDecodeError, ValueError):
            return {}
    return {}


class FakeGraph:
    """Graph as the Facebook Page and the Instagram account see it, in memory."""

    def __init__(self, recorder: Recorder, *, facebook_auto_story: bool = True) -> None:
        self.rec = recorder
        #: Facebook adds its own story card for every reel on the Page (meta_surfaces).
        self.facebook_auto_story = facebook_auto_story
        self._ids = itertools.count(1)
        self.uploads: Dict[str, str] = {}  # upload id -> sha256 of the bytes it holds
        self.fb_reels: Dict[str, Dict[str, Any]] = {}
        self.fb_stories: List[Dict[str, Any]] = []
        self.fb_story_uploads: Dict[str, Dict[str, Any]] = {}
        self.ig_containers: Dict[str, Dict[str, Any]] = {}
        self.ig_media: Dict[str, Dict[str, Any]] = {}
        self.comments: Dict[str, List[Dict[str, Any]]] = {}

    def _id(self, prefix: str = "") -> str:
        return f"{prefix}{90000000000 + next(self._ids)}"

    # The session interface every Graph client calls through.
    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        method = method.lower()
        parts = urlsplit(url)
        params = dict(kwargs.get("params") or {})
        data = kwargs.get("data")
        if parts.hostname == RUPLOAD_HOST:
            return self._rupload(parts.path, data)
        segments = [s for s in parts.path.split("/") if s]
        version, path = segments[0], segments[1:]
        del version
        form = _form(data)
        return self._route(method, path, params, form)

    def _error(self, op: str) -> Optional[FakeResponse]:
        fault = self.rec.fault_for(op)
        if fault is None:
            return None
        if isinstance(fault.answer, BaseException):
            raise fault.answer
        status, body = fault.answer
        return FakeResponse(status, body)

    def _rupload(self, path: str, data: Any) -> FakeResponse:
        upload_id = path.rstrip("/").rsplit("/", 1)[-1]
        platform = "instagram" if "ig-api-upload" in path else "facebook"
        story = upload_id in self.fb_story_uploads or (
            self.ig_containers.get(upload_id, {}).get("media_type") == "STORIES"
        )
        op = f"{platform}.{'story_upload' if story else 'upload'}"
        self.rec.call(platform, op, upload=upload_id)
        failed = self._error(op)
        if failed is not None:
            return failed
        self.uploads[upload_id] = sha256_of(data if data is not None else b"")
        return FakeResponse(200, {"success": True})

    def _route(self, method: str, path: List[str], params: dict, form: dict) -> FakeResponse:
        node = path[0] if path else ""
        edge = path[1] if len(path) > 1 else ""
        if node == FAKE_PAGE_ID:
            return self._page(method, edge, params, form)
        if node == FAKE_IG_USER_ID:
            return self._ig(method, edge, params, form)
        if edge == "comments":
            return self._comments(method, node, params, form)
        if method == "get":
            return self._read_object(node, params)
        if method == "post" and node in self._comment_index():
            return self._edit_comment(node, form)
        if method == "delete":
            return self._delete_comment(node)
        return FakeResponse(400, {"error": {"code": 100, "message": f"unknown call {path}"}})

    # Facebook Page -------------------------------------------------------------
    def _page(self, method: str, edge: str, params: dict, form: dict) -> FakeResponse:
        if edge == "video_reels" and method == "post":
            phase = form.get("upload_phase")
            if phase == "start":
                self.rec.call("facebook", "reel_start")
                failed = self._error("facebook.reel_start")
                if failed is not None:
                    return failed
                vid = self._id()
                self.fb_reels[vid] = {"state": "started"}
                url = f"https://{RUPLOAD_HOST}/video-upload/v21.0/{vid}"
                return FakeResponse(200, {"video_id": vid, "upload_url": url})
            vid = form.get("video_id", "")
            self.rec.call("facebook", "reel_finish", video=vid)
            failed = self._error("facebook.reel_finish")
            if failed is not None:
                return failed
            reel = self.fb_reels.get(vid)
            if reel is None or vid not in self.uploads:
                return FakeResponse(400, {"error": {"code": 100, "message": "no upload"}})
            when = _now()
            scheduled = form.get("scheduled_publish_time")
            reel.update(
                state="published", description=form.get("description", ""),
                created=when.isoformat(), sha=self.uploads[vid], post_id=f"{FAKE_PAGE_ID}_{vid}",
            )  # fmt: skip
            self.rec.send(
                "facebook", "reel", target=vid, media_sha256=self.uploads[vid],
                caption=reel["description"],
                detail={"video_state": form.get("video_state"), "scheduled_publish_time": scheduled},
            )  # fmt: skip
            if self.facebook_auto_story:
                self.fb_stories.append(
                    {
                        "post_id": self._id(),
                        "status": "PUBLISHED",
                        "creation_time": str(int(when.timestamp())),
                        "media_type": "video",
                        "media_id": vid,
                    }  # fmt: skip
                )
            return FakeResponse(200, {"success": True, "post_id": reel["post_id"]})
        if edge == "video_stories" and method == "post":
            phase = form.get("upload_phase")
            if phase == "start":
                self.rec.call("facebook", "story_start")
                failed = self._error("facebook.story_start")
                if failed is not None:
                    return failed
                vid = self._id()
                self.fb_story_uploads[vid] = {}
                url = f"https://{RUPLOAD_HOST}/video-upload/v21.0/{vid}"
                return FakeResponse(200, {"video_id": vid, "upload_url": url})
            vid = form.get("video_id", "")
            self.rec.call("facebook", "story_finish", video=vid)
            failed = self._error("facebook.story_finish")
            if failed is not None:
                return failed
            story_id = self._id()
            self.fb_stories.append(
                {
                    "post_id": story_id,
                    "status": "PUBLISHED",
                    "creation_time": str(int(_now().timestamp())),
                    "media_type": "video",
                    "media_id": vid,
                }  # fmt: skip
            )
            self.rec.send(
                "facebook", "story", target=story_id, media_sha256=self.uploads.get(vid, "")
            )
            return FakeResponse(200, {"success": True, "post_id": story_id})
        if method == "get" and edge == "stories":
            self.rec.call("facebook", "read_stories")
            return FakeResponse(200, {"data": list(self.fb_stories)})
        if method == "get" and edge in ("video_reels", "videos", "posts"):
            self.rec.call("facebook", f"read_{edge}")
            rows = [
                {
                    "id": vid,
                    "description": r.get("description", ""),
                    "message": r.get("description", ""),
                    "created_time": r.get("created"),
                    "permalink_url": f"/reel/{vid}/",
                }  # fmt: skip
                for vid, r in reversed(list(self.fb_reels.items()))
                if r.get("state") == "published"
            ]
            return FakeResponse(200, {"data": rows})
        return FakeResponse(400, {"error": {"code": 100, "message": f"unknown page edge {edge}"}})

    # Instagram account ----------------------------------------------------------
    def _ig(self, method: str, edge: str, params: dict, form: dict) -> FakeResponse:
        if edge == "content_publishing_limit":
            self.rec.call("instagram", "publishing_limit")
            failed = self._error("instagram.publishing_limit")
            if failed is not None:
                return failed
            used = sum(1 for m in self.ig_media.values() if m["product"] == "REELS")
            body = {"data": [{"quota_usage": used, "config": {"quota_total": 100, "quota_duration": 86400}}]}  # fmt: skip
            return FakeResponse(200, body)
        if edge == "media" and method == "post":
            kind = form.get("media_type", "")
            op = "story_container" if kind == "STORIES" else "container"
            self.rec.call("instagram", op)
            failed = self._error(f"instagram.{op}")
            if failed is not None:
                return failed
            cid = self._id()
            self.ig_containers[cid] = {
                "media_type": kind, "caption": form.get("caption", ""), "status": "FINISHED",
            }  # fmt: skip
            uri = f"https://{RUPLOAD_HOST}/ig-api-upload/v21.0/{cid}"
            return FakeResponse(200, {"id": cid, "uri": uri})
        if edge == "media_publish" and method == "post":
            cid = form.get("creation_id", "")
            container = self.ig_containers.get(cid)
            story = bool(container) and container["media_type"] == "STORIES"
            op = "story_publish" if story else "publish"
            self.rec.call("instagram", op, container=cid)
            failed = self._error(f"instagram.{op}")
            if failed is not None:
                return failed
            if container is None or cid not in self.uploads:
                return FakeResponse(400, {"error": {"code": 9007, "error_subcode": 2207027, "message": "Media ID is not available"}})  # fmt: skip
            media_id = self._id()
            product = "STORY" if story else "REELS"
            self.ig_media[media_id] = {
                "caption": container["caption"], "timestamp": _now().isoformat(),
                "permalink": f"https://www.instagram.com/reel/R{media_id}/", "product": product,
                "sha": self.uploads[cid],
            }  # fmt: skip
            container["status"] = "PUBLISHED"
            container["media_id"] = media_id
            self.rec.send(
                "instagram", "story" if story else "reel", target=media_id,
                media_sha256=self.uploads[cid], caption=container["caption"],
            )  # fmt: skip
            return FakeResponse(200, {"id": media_id})
        if method == "get" and edge in ("media", "stories"):
            self.rec.call("instagram", f"read_{edge}")
            want_story = edge == "stories"
            rows = [
                {
                    "id": mid,
                    "caption": m["caption"],
                    "timestamp": m["timestamp"],
                    "permalink": m["permalink"],
                    "media_product_type": m["product"],
                }  # fmt: skip
                for mid, m in reversed(list(self.ig_media.items()))
                if (m["product"] == "STORY") == want_story
            ]
            return FakeResponse(200, {"data": rows})
        return FakeResponse(400, {"error": {"code": 100, "message": f"unknown ig edge {edge}"}})

    # Objects ----------------------------------------------------------------------
    def _read_object(self, node: str, params: dict) -> FakeResponse:
        if node in self.fb_reels:
            self.rec.call("facebook", "read_reel", video=node)
            reel = self.fb_reels[node]
            done = reel.get("state") == "published"
            status = {
                "video_status": "ready" if done else "upload_complete",
                "uploading_phase": {"status": "complete", "bytes_transferred": 1},
                "publishing_phase": {"status": "complete" if done else "not_started",
                                     "publish_status": "published" if done else "not_published"},
            }  # fmt: skip
            body = {"id": node, "status": status, "permalink_url": f"/reel/{node}/", "description": reel.get("description", "")}  # fmt: skip
            if reel.get("created"):
                body["created_time"] = reel["created"]
            return FakeResponse(200, body)
        if node in self.ig_containers:
            self.rec.call("instagram", "read_container", container=node)
            container = self.ig_containers[node]
            if container.get("status") == "PUBLISHED":
                return FakeResponse(200, {"id": container["media_id"], "status_code": "PUBLISHED"})
            return FakeResponse(200, {"id": node, "status_code": container["status"]})
        if node in self.ig_media:
            self.rec.call("instagram", "read_media", media=node)
            media = self.ig_media[node]
            body = {
                "id": node, "permalink": media["permalink"], "caption": media["caption"],
                "timestamp": media["timestamp"], "media_type": "VIDEO",
                "media_product_type": media["product"],
            }  # fmt: skip
            return FakeResponse(200, body)
        index = self._comment_index()
        if node in index:
            self.rec.call("graph", "read_comment", comment=node)
            return FakeResponse(200, index[node])
        return FakeResponse(400, {"error": {"code": 100, "error_subcode": 33, "message": "Object does not exist"}})  # fmt: skip

    def _comment_index(self) -> Dict[str, Dict[str, Any]]:
        return {c["id"]: c for rows in self.comments.values() for c in rows}

    def _platform_of(self, node: str) -> str:
        if node in self.ig_media or node in self.ig_containers:
            return "instagram"
        return "facebook"

    def _comments(self, method: str, node: str, params: dict, form: dict) -> FakeResponse:
        platform = self._platform_of(node)
        rows = self.comments.setdefault(node, [])
        if method == "get":
            self.rec.call(platform, "read_comments", target=node)
            return FakeResponse(200, {"data": list(rows)})
        self.rec.call(platform, "comment_post", target=node)
        failed = self._error(f"{platform}.comment_post")
        if failed is not None:
            return failed
        own = FAKE_IG_USER_ID if platform == "instagram" else FAKE_PAGE_ID
        text = form.get("message", "")
        comment = {"id": self._id(), "message": text, "text": text, "from": {"id": own}}
        rows.append(comment)
        self.rec.send(platform, "comment", target=node, caption=text)
        return FakeResponse(200, {"id": comment["id"]})

    def _edit_comment(self, node: str, form: dict) -> FakeResponse:
        comment = self._comment_index()[node]
        comment["message"] = comment["text"] = form.get("message", comment["message"])
        self.rec.send("facebook", "comment", target=node, caption=comment["message"], detail={"edit": True})  # fmt: skip
        return FakeResponse(200, {"success": True})

    def _delete_comment(self, node: str) -> FakeResponse:
        for rows in self.comments.values():
            rows[:] = [c for c in rows if c["id"] != node]
        self.rec.call("graph", "delete_comment", comment=node)
        return FakeResponse(200, {"success": True})


# --- YouTube ---------------------------------------------------------------------------


class _Request:
    def __init__(self, fake: "FakeYouTube", resource: str, method: str, kwargs: dict) -> None:
        self._fake, self._resource, self._method, self._kwargs = fake, resource, method, kwargs
        self.resumable = kwargs.get("media_body")

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        return self._fake.handle(self._resource, self._method, self._kwargs)

    def next_chunk(self, *args: Any, **kwargs: Any) -> Tuple[None, Any]:
        return None, self.execute()


class _Resource:
    def __init__(self, fake: "FakeYouTube", name: str) -> None:
        self._fake, self._name = fake, name

    def __getattr__(self, method: str):
        if method.startswith("_"):
            raise AttributeError(method)
        return lambda **kwargs: _Request(self._fake, self._name, method, kwargs)


class FakeYouTubeService:
    """``googleapiclient``'s service object, for the resources the publish path uses."""

    def __init__(self, fake: "FakeYouTube") -> None:
        self._fake = fake

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda: _Resource(self._fake, name)


def _media_file(media_body: Any) -> Optional[Path]:
    for attr in ("_filename", "filename"):
        value = getattr(media_body, attr, None)
        if value:
            return Path(value)
    return None


class FakeYouTube:
    """The channel, in memory: uploads, playlists and comment threads."""

    def __init__(self, recorder: Recorder) -> None:
        self.rec = recorder
        self._ids = itertools.count(1)
        self.videos: Dict[str, Dict[str, Any]] = {}
        self.playlists: Dict[str, str] = {}
        self.threads: Dict[str, List[Dict[str, Any]]] = {}

    def service(self) -> FakeYouTubeService:
        return FakeYouTubeService(self)

    def _id(self, prefix: str) -> str:
        return f"{prefix}{next(self._ids):09d}"

    def _fail(self, op: str) -> None:
        fault = self.rec.fault_for(op)
        if fault is None:
            return
        if isinstance(fault.answer, BaseException):
            raise fault.answer
        raise _http_error(*fault.answer)

    def handle(self, resource: str, method: str, kwargs: dict) -> Any:
        key = f"{resource}.{method}"
        handler = getattr(self, "_" + key.replace(".", "_"), None)
        self.rec.call("youtube", key)
        if handler is None:
            raise _http_error(400, {"error": {"message": f"rehearsal: no fake for {key}"}})
        return handler(**kwargs)

    def _videos_insert(self, part: str = "", body: Optional[dict] = None, media_body: Any = None, **_: Any) -> dict:  # fmt: skip
        self._fail("youtube.insert")
        body = body or {}
        path = _media_file(media_body)
        sha = sha256_of(path.read_bytes()) if path and path.is_file() else ""
        vid = self._id("rh")
        snippet, status = body.get("snippet") or {}, body.get("status") or {}
        self.videos[vid] = {
            "snippet": {**snippet, "publishedAt": _now().isoformat().replace("+00:00", "Z")},
            "status": {**status, "uploadStatus": "processed"}, "sha": sha,
        }  # fmt: skip
        self.rec.send(
            "youtube", "reel", target=vid, media_sha256=sha, caption=snippet.get("title", ""),
            detail={"description": snippet.get("description", ""), "tags": snippet.get("tags", []),
                    "privacyStatus": status.get("privacyStatus"), "publishAt": status.get("publishAt")},
        )  # fmt: skip
        return {"id": vid}

    def _videos_list(self, id: str = "", **_: Any) -> dict:  # noqa: A002 -- the API's own name
        items = []
        for vid in [v for v in str(id).split(",") if v]:
            video = self.videos.get(vid)
            if video is None:
                continue
            status = dict(video["status"])
            publish_at = status.get("publishAt")
            if publish_at and datetime.fromisoformat(publish_at.replace("Z", "+00:00")) <= _now():
                status["privacyStatus"] = "public"
            items.append(
                {
                    "id": vid,
                    "snippet": video["snippet"],
                    "status": status,
                    "contentDetails": {"duration": "PT20S"},
                }  # fmt: skip
            )
        return {"items": items}

    def _videos_update(self, body: Optional[dict] = None, **_: Any) -> dict:
        return body or {}

    def _channels_list(self, **_: Any) -> dict:
        return {"items": [{"id": FAKE_CHANNEL_ID, "snippet": {"title": "rehearsal"},
                           "contentDetails": {"relatedPlaylists": {"uploads": "UUrehearsal"}}}]}  # fmt: skip

    def _playlistItems_list(self, playlistId: str = "", **_: Any) -> dict:  # noqa: N802,N803
        if playlistId != "UUrehearsal":
            return {"items": []}
        return {"items": [{"contentDetails": {"videoId": v}} for v in reversed(list(self.videos))]}

    def _playlistItems_insert(self, body: Optional[dict] = None, **_: Any) -> dict:  # noqa: N802
        self.rec.call("youtube", "playlist_add", body=body)
        return {"id": self._id("pli")}

    def _playlists_list(self, **_: Any) -> dict:
        return {
            "items": [{"id": pid, "snippet": {"title": t}} for t, pid in self.playlists.items()]
        }

    def _playlists_insert(self, body: Optional[dict] = None, **_: Any) -> dict:
        title = ((body or {}).get("snippet") or {}).get("title", "")
        pid = self.playlists.setdefault(title, self._id("PL"))
        return {"id": pid}

    def _commentThreads_list(self, videoId: str = "", **_: Any) -> dict:  # noqa: N802,N803
        return {"items": list(self.threads.get(videoId, []))}

    def _commentThreads_insert(self, body: Optional[dict] = None, **_: Any) -> dict:  # noqa: N802
        self._fail("youtube.comment_post")
        snippet = (body or {}).get("snippet") or {}
        video = snippet.get("videoId", "")
        text = ((snippet.get("topLevelComment") or {}).get("snippet") or {}).get("textOriginal", "")
        tid = self._id("Ug")
        top = {"id": tid, "snippet": {"textOriginal": text, "textDisplay": text,
                                      "authorChannelId": {"value": FAKE_CHANNEL_ID}}}  # fmt: skip
        self.threads.setdefault(video, []).append({"id": tid, "snippet": {"topLevelComment": top}})
        self.rec.send("youtube", "comment", target=video, caption=text)
        return {"id": tid}

    def _comments_list(self, id: str = "", **_: Any) -> dict:  # noqa: A002
        found = [
            t["snippet"]["topLevelComment"]
            for rows in self.threads.values()
            for t in rows
            if t["id"] == id
        ]
        return {"items": found}


def _http_error(status: int, body: Any):
    """A ``googleapiclient`` ``HttpError`` with ``status`` and a JSON ``body``."""
    import httplib2
    from googleapiclient.errors import HttpError

    content = json.dumps(body if isinstance(body, dict) else {"error": {"message": str(body)}})
    return HttpError(httplib2.Response({"status": status}), content.encode())


# --- the site and the phone push -----------------------------------------------------


_TRIP_PATH = re.compile(r"^/api/journal/([a-z0-9-]{1,60})$")


class FakeSite:
    """The journal site as a visitor reads it: the trip list and each trip's public
    days. It answers a ``Python-urllib`` agent with 403, as the live site does (#789).
    ``public`` holds the days the simulated site shows; a drill can empty it, or make
    every read answer ``status`` (403, 500, ...)."""

    def __init__(self, recorder: Recorder, trips_json: str, public: Dict[str, List[str]]) -> None:
        self.rec = recorder
        self.trips_json = trips_json
        self.public = public
        self.status: Optional[int] = None

    def answer(self, method: str, url: str, headers: Dict[str, str]) -> Tuple[int, bytes]:
        parts = urlsplit(url)
        agent = {k.lower(): v for k, v in headers.items()}.get("user-agent", "")
        self.rec.call("site", f"{method} {parts.path}", agent=agent)
        if "python-urllib" in agent.lower():
            return 403, b"forbidden"
        if self.status is not None:
            return self.status, b"refused"
        if parts.path.endswith("/journal-trips.json"):
            return 200, self.trips_json.encode()
        found = _TRIP_PATH.match(parts.path)
        if found:
            days = {n: {"public": True} for n in self.public.get(found[1], [])}
            return 200, json.dumps({"days": days}).encode()
        return 404, b"not found"
