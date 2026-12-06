"""Every post and reel lands exactly once on each Meta surface the brand lists.

The four surfaces are the Facebook feed, the Instagram feed, the Facebook story
and the Instagram story (owner, 2026-12-04). ``surfaces:`` in ``brand.yaml``
says, per content type, which the pipeline posts (``pipeline``) and which Meta
makes by itself (``auto``). The default: a photo post's four are all the
pipeline's; a reel's Facebook story is Facebook's own card (it adds one for
every Facebook reel, pipeline-posted ones included), so it is never posted here,
only checked to have appeared exactly once (``/{page}/stories``).

A story goes out only after its feed post on the same platform is confirmed
live. Before each story request, at reserve and again at claim, this module
looks for the content on that surface: the recorded mark first, then a read of
the surface itself (``/{page}/stories`` and ``/{ig}/stories``). A match is
recorded ``already_live`` and nothing is posted. A request whose answer was lost
is ``unconfirmed`` and is never sent again by itself.

A second feed post carrying the same content (Meta's "Crossposted" copy, from
posting by hand in Business Suite or the app) or a story this pipeline did not
post right when a photo post went live means a Meta auto-share is on: that is said loudly (journal line and phone push,
once per content and surface). Nothing is ever deleted here.

The Graph story clients are ``publishing/meta_story_clients.py``; this module
takes any client with ``read_stories``, ``read_feed`` and ``publish_story`` (or
``start_story``/``finish_story``).
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

import yaml

from gomoveshift.publishing.queue import is_auth_blocked

log = logging.getLogger(__name__)

FACEBOOK, INSTAGRAM = "facebook", "instagram"
SURFACES = ("facebook_feed", "instagram_feed", "facebook_story", "instagram_story")
FEED = {FACEBOOK: "facebook_feed", INSTAGRAM: "instagram_feed"}
STORY = {FACEBOOK: "facebook_story", INSTAGRAM: "instagram_story"}

#: A story this pipeline did not post, made this close to the feed post going
#: live, is Meta's auto-share (owner saw them "at the same minute", 2026-12-03).
AUTO_SHARE_WINDOW = timedelta(minutes=15)
CLOCK_SKEW = timedelta(minutes=2)
#: Stories vanish from the read after 24 h. Past this, a story could have come
#: and gone unseen, so none is posted automatically: the owner is told.
STORY_POST_WINDOW = timedelta(hours=12)
#: The caption's first words identify a feed post; tags may differ.
MATCH_CHARS, MIN_MATCH_CHARS = 100, 20
#: A posted story not read back on the surface this long after it was posted is an alert.
VERIFY_WINDOW = timedelta(minutes=30)
#: ``source`` of a pipeline story read back on the surface, and of one not seen yet.
VERIFIED, NOT_SEEN = "posted by the pipeline, verified", "posted by the pipeline, not yet seen"
#: Prefix of the alert line (journal and push) for a story that did not go out.
FAILED_PREFIX = "META STORY FAILED"
#: A Meta story lasts 24 h: a photo post's story is handled by the recurring story
#: pass (``dispatch-queue``) this long after the feed post went live, then let go.
STORY_LIFETIME = timedelta(hours=24)
#: ``meta_surface_alerts`` kind marking one failed story step: the next one alerts.
ERROR_SEEN = "story_error_seen"
#: Container still processing: read again on a later pass, at most this often.
CONTAINER_TRIES = 12
CONTAINER_RETRY_AFTER = timedelta(minutes=5)

RESERVED, CONTAINER, LIVE = "reserved", "container", "live"
ALREADY_LIVE, UNCONFIRMED, REFUSED, MISSED = "already_live", "unconfirmed", "refused", "missed"
#: Meta's own story: one seen (``auto_verified``), none or several (``auto_wrong``,
#: pushed), or no read possible before the window closed (``auto_unverified``).
AUTO_VERIFIED, AUTO_WRONG, AUTO_UNVERIFIED = "auto_verified", "auto_wrong", "auto_unverified"
#: Marks that stop any further request for that content on that surface.
FINAL = (LIVE, ALREADY_LIVE, UNCONFIRMED, REFUSED, MISSED, RESERVED)
AUTO_FINAL = (AUTO_VERIFIED, AUTO_WRONG, AUTO_UNVERIFIED)

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta_surface_posts (
    content_key TEXT NOT NULL, surface TEXT NOT NULL, state TEXT NOT NULL,
    post_id TEXT, source TEXT NOT NULL DEFAULT '', tries INTEGER NOT NULL DEFAULT 0,
    retry_after TEXT, noted_at TEXT NOT NULL,
    PRIMARY KEY (content_key, surface)
);
CREATE TABLE IF NOT EXISTS meta_surface_alerts (
    content_key TEXT NOT NULL, surface TEXT NOT NULL, kind TEXT NOT NULL,
    noted_at TEXT NOT NULL, PRIMARY KEY (content_key, surface, kind)
);
CREATE TABLE IF NOT EXISTS meta_story_photos (
    content_key TEXT NOT NULL, platform TEXT NOT NULL, post_id TEXT NOT NULL,
    live_at TEXT NOT NULL, image_url TEXT, caption TEXT NOT NULL DEFAULT '',
    noted_at TEXT NOT NULL, image_path TEXT, image_sha256 TEXT,
    PRIMARY KEY (content_key, platform)
);
CREATE TABLE IF NOT EXISTS meta_story_reels (
    content_key TEXT NOT NULL, platform TEXT NOT NULL, post_id TEXT NOT NULL,
    live_at TEXT NOT NULL, video_path TEXT, video_seconds REAL, video_sha256 TEXT,
    caption TEXT NOT NULL DEFAULT '', noted_at TEXT NOT NULL,
    PRIMARY KEY (content_key, platform)
);
"""


class SurfaceConfigError(ValueError):
    """A ``surfaces:`` block naming an unknown type, surface or mode, or a story without its feed."""


#: Content types: a photo post (``Content.kind`` "photo") and a reel ("video").
CONTENT_TYPES = ("photo", "reel")
TYPE_OF_KIND = {"photo": "photo", "video": "reel"}
#: ``pipeline``: this pipeline posts the surface. ``auto``: Meta makes it by
#: itself; the pipeline never posts it and only checks that exactly one appeared.
PIPELINE, AUTO = "pipeline", "auto"
#: Owner's Business Suite, 2026-12-04: Facebook adds a Page story card for every
#: Facebook reel by itself (pipeline-posted ones included) and none for a photo
#: post; pipeline-posted reels are never auto-crossposted between FB and IG.
DEFAULT_SURFACES: Mapping[str, Mapping[str, str]] = {
    "photo": {s: PIPELINE for s in SURFACES},
    "reel": {
        "facebook_feed": PIPELINE,
        "instagram_feed": PIPELINE,
        "facebook_story": AUTO,
        "instagram_story": PIPELINE,
    },
}


def _parse_type(name: str, raw: Any) -> Dict[str, str]:
    if isinstance(raw, list):
        if len(set(raw)) != len(raw):
            raise SurfaceConfigError(f"surfaces.{name}: repeated {raw}")
        raw = {s: PIPELINE for s in raw}
    if not isinstance(raw, dict) or not raw:
        raise SurfaceConfigError(
            f"surfaces.{name}: a non-empty list of {', '.join(SURFACES)}, or surface: pipeline|auto"
        )
    for surface, mode in raw.items():
        if surface not in SURFACES or mode not in (PIPELINE, AUTO):
            raise SurfaceConfigError(f"surfaces.{name}: unknown {surface!r}: {mode!r}")
        if mode == AUTO and surface not in STORY.values():
            raise SurfaceConfigError(f"surfaces.{name}: only a story can be auto ({surface})")
    for platform, story in STORY.items():
        if story in raw and FEED[platform] not in raw:
            raise SurfaceConfigError(
                f"surfaces.{name}: {story} needs {FEED[platform]} (a story follows its feed post)"
            )
        if FEED[platform] in raw and story not in raw:
            # Owner, 2026-12-06: every post and reel gets its story on each platform.
            raise SurfaceConfigError(
                f"surfaces.{name}: {FEED[platform]} needs {story} (every post gets its story)"
            )
    return {s: raw[s] for s in SURFACES if s in raw}


def parse_surfaces(raw: Any) -> Dict[str, Dict[str, str]]:
    """``surfaces:`` from a brand config, per content type (``photo``, ``reel``):
    each a list of surfaces the pipeline posts, or ``surface: pipeline|auto``. A
    type left out keeps its default (:data:`DEFAULT_SURFACES`); absent altogether
    means the defaults. An unknown type, surface or mode, an empty list, a repeat,
    an auto feed, a story without its own feed or a feed without its story is refused: a typo must never
    quietly drop or add a surface."""
    parsed = {t: dict(v) for t, v in DEFAULT_SURFACES.items()}
    if raw is None:
        return parsed
    if not isinstance(raw, dict) or not raw:
        raise SurfaceConfigError(f"surfaces: a mapping of {', '.join(CONTENT_TYPES)}")
    unknown = [t for t in raw if t not in CONTENT_TYPES]
    if unknown:
        raise SurfaceConfigError(
            f"surfaces: unknown content type {unknown}; known: {CONTENT_TYPES}"
        )
    for name, value in raw.items():
        parsed[name] = _parse_type(name, value)
    return parsed


def brand_surfaces(
    slug: Optional[str] = None, brands_dir: Optional[Path] = None
) -> Dict[str, Dict[str, str]]:
    """The brand's ``surfaces:`` (``brand.yaml``, host overlay first)."""
    from gomoveshift.publishing.brand_policy import BRAND_SLUG, brand_dir

    path = brand_dir(slug or BRAND_SLUG, brands_dir) / "brand.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
    return parse_surfaces(raw.get("surfaces") if isinstance(raw, dict) else None)


#: Columns added to ``meta_story_photos`` after it first shipped: the approved
#: photo's file and sha256, for a Facebook story uploaded from its bytes.
PHOTO_FILE_COLUMNS = ("image_path", "image_sha256")


def init_ledger(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()
    have = {row[1] for row in conn.execute("PRAGMA table_info(meta_story_photos)")}
    missing = [c for c in PHOTO_FILE_COLUMNS if c not in have]
    if missing:  # a ledger made before them: added, nothing else changes
        with conn:
            for column in missing:
                conn.execute(f"ALTER TABLE meta_story_photos ADD COLUMN {column} TEXT")


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _when(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            moment = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            return None
    return moment if moment.tzinfo else None


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def recorded(conn: sqlite3.Connection, key: str, surface: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT state, post_id, source, tries, retry_after, noted_at FROM meta_surface_posts "
        "WHERE content_key=? AND surface=?",
        (key, surface),
    ).fetchone()
    if row is None:
        return None
    keys = ("state", "post_id", "source", "tries", "retry_after", "noted_at")
    return dict(zip(keys, tuple(row)))


def _set(conn, key, surface, state, post_id=None, source="", *, now, tries=None, retry_after=None):
    with conn:
        conn.execute(
            "INSERT INTO meta_surface_posts (content_key, surface, state, post_id, source, tries, "
            "retry_after, noted_at) VALUES (?,?,?,?,?,COALESCE(?,0),?,?) "
            "ON CONFLICT(content_key, surface) DO UPDATE SET state=excluded.state, "
            "post_id=COALESCE(excluded.post_id, post_id), source=excluded.source, "
            "tries=COALESCE(?, tries), retry_after=excluded.retry_after, noted_at=excluded.noted_at",
            (key, surface, state, post_id, source, tries, retry_after, _iso(now), tries),
        )


def _noter(conn, key, surface, now) -> Callable[..., None]:
    """``note(state, post_id, source, **kw)``: this content's mark on this surface."""

    def note(state, post_id=None, source="", **kw):
        _set(conn, key, surface, state, post_id, source, now=now(), **kw)

    return note


def _reserve(conn, key, surface, now) -> bool:
    """Claim the surface for this content; False when any mark already exists."""
    with conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO meta_surface_posts (content_key, surface, state, source, noted_at) "
            "VALUES (?,?,?,?,?)",
            (key, surface, RESERVED, "reserved before the request", _iso(now)),
        )
    return cursor.rowcount == 1


@dataclass(frozen=True)
class FeedPost:
    """A feed post confirmed live: its Graph id and when it went live."""

    post_id: str
    live_at: datetime


@dataclass(frozen=True)
class Content:
    """One photo post or reel. ``key`` is stable for the content (a job or reel id);
    ``match_texts`` are its journal link, caption and day key, as posted."""

    key: str
    kind: str  # "photo" | "video"
    feed: Mapping[str, FeedPost]
    match_texts: Tuple[str, ...] = ()
    image_url: Optional[str] = None
    video_path: Optional[Path] = None
    video_seconds: Optional[float] = None
    #: The approved reel's sha256: a story client posts the file only when it still
    #: matches (a reel delivered by the media bridge); None posts it unchecked.
    video_sha256: Optional[str] = None
    #: The approved photo's file and sha256 (a photo post's first photo): a
    #: Facebook story uploads these bytes when the photo has no public address
    #: (a Picker photo); the bytes must still match ``image_sha256``.
    image_path: Optional[Path] = None
    image_sha256: Optional[str] = None
    #: Platforms whose feed row was closed by hand (``day-reels already-posted``) or as
    #: live elsewhere: no post id or real post time is recorded, so the story pass
    #: reads the live post from the account's feed before its story.
    hand_closed: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Found:
    surface: str
    post_id: str
    source: str
    unattributed: bool = False


def _matches(content: Content, text: str) -> bool:
    body = _norm(text)
    for raw in content.match_texts:
        probe = _norm(raw)
        if probe.startswith("https://") and probe in body:
            return True
        probe = probe[:MATCH_CHARS]
        if len(probe) >= MIN_MATCH_CHARS and probe in body:
            return True
    return False


def feed_matches(content: Content, platform: str, posts: Iterable[Mapping[str, Any]]) -> List[str]:
    """Ids of the feed posts on ``platform`` that carry this content: its recorded
    id, or its link/caption/day key. Only posts made after the content was ready."""
    own = content.feed.get(platform)
    since = (own.live_at if own else None) or datetime.min.replace(tzinfo=timezone.utc)
    found = []
    for post in posts:
        pid = str(post.get("id") or "")
        if own and pid and (pid == own.post_id or own.post_id.endswith("_" + pid)):
            found.append(pid)
            continue
        created = post.get("created")
        if isinstance(created, datetime) and created < since - timedelta(days=3):
            continue
        if pid and _matches(content, str(post.get("text") or "")):
            found.append(pid)
    return found


def crossposted_copies(
    content: Content, platform: str, posts: Iterable[Mapping[str, Any]]
) -> List[str]:
    """Feed posts carrying this content that are not the one this pipeline posted:
    Meta's auto-share made them ("Crossposted" in Business Suite)."""
    own = content.feed.get(platform)
    return [
        pid
        for pid in feed_matches(content, platform, posts)
        if not own or (pid != own.post_id and not own.post_id.endswith("_" + pid))
    ]


def _claimed_elsewhere(conn, story_id: str, surface: str, key: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM meta_surface_posts WHERE surface=? AND post_id=? AND content_key<>?",
            (surface, story_id, key),
        ).fetchone()
        is not None
    )


def story_match(
    conn: sqlite3.Connection, content: Content, platform: str, stories: Iterable[Mapping[str, Any]]
) -> Optional[Found]:
    """The live story that is this content's: the recorded story id; a story whose
    media is the feed post; else one this pipeline did not post, made right when
    the feed post went live (Meta's auto-share)."""
    surface, feed = STORY[platform], content.feed.get(platform)
    mark = recorded(conn, content.key, surface)
    mine = (mark or {}).get("post_id") or ""
    unattributed = None
    for story in stories:
        sid = str(story.get("id") or "")
        if not sid:
            continue
        if mine and sid == mine:
            return Found(surface, sid, f"live {platform} story (recorded id)")
        if feed and str(story.get("media_id") or "") in (feed.post_id, feed.post_id.split("_")[-1]):
            return Found(surface, sid, f"live {platform} story of the feed post")
        created = story.get("created")
        if (
            unattributed is None
            and feed
            and isinstance(created, datetime)
            and feed.live_at - CLOCK_SKEW <= created <= feed.live_at + AUTO_SHARE_WINDOW
            and not _claimed_elsewhere(conn, sid, surface, content.key)
        ):
            unattributed = Found(surface, sid, f"{platform} story not posted by the pipeline", True)
    return unattributed


class StoryNotSentError(Exception):
    """Nothing was created on Meta: the reservation is released, or refused for good.

    ``again_now=False``: not asked again in the same pass (a byte upload whose
    answer was lost or refused); the next pass reads the surface before it asks."""

    def __init__(self, message: str, *, permanent: bool = False, again_now: bool = True):
        super().__init__(message)
        self.permanent = permanent
        self.again_now = again_now


class StoryPendingError(Exception):
    """An Instagram story container is still processing; a later pass resumes it."""

    def __init__(self, container_id: str):
        super().__init__(f"story container {container_id} still processing")
        self.container_id = container_id


@dataclass
class StoryResult:
    posted: int = 0
    already_live: int = 0
    waiting: int = 0
    held: List[str] = field(default_factory=list)
    alerts: List[str] = field(default_factory=list)


def _alert_once(
    conn, key, surface, kind, message, alert, result, now, prefix="META AUTO-SHARE"
) -> None:
    with conn:
        new = conn.execute(
            "INSERT OR IGNORE INTO meta_surface_alerts VALUES (?,?,?,?)",
            (key, surface, kind, _iso(now)),
        ).rowcount
    line = f"{prefix}: {message}"
    result.alerts.append(line)
    if new:
        alert(line)


AUTO_SHARE_HINT = (
    "Meta auto-share looks on: turn off sharing to Facebook/Instagram and to the story "
    "in Accounts Center and the Page settings; nothing was deleted"
)


def post_stories(
    conn: sqlite3.Connection,
    contents: Iterable[Content],
    *,
    surfaces: Mapping[str, Mapping[str, str]],
    clients: Mapping[str, Any],
    alert: Callable[[str], None],
    now: Callable[[], datetime],
    pause: Optional[Callable[[str, BaseException], Any]] = None,
) -> StoryResult:
    """For each content, each platform whose story its type lists (``surfaces``,
    from :func:`parse_surfaces`), once its feed post there is confirmed live:
    ``pipeline`` posts the story once; ``auto`` posts nothing and checks that
    Meta's own story appeared exactly once. ``clients`` maps a platform to its
    story client (``read_stories``, ``read_feed`` and ``publish_story`` or
    ``start_story``/``finish_story``). A failed read holds that story; nothing
    is posted without a clean read. A platform that refuses its access token is
    left alone for the rest of the pass and handed to ``pause`` (the drain's
    ``queue.pause_for_auth``); a story it refused stays unsent, to be asked again
    once the token works."""
    init_ledger(conn)
    result = StoryResult()
    refused: set = set()
    for content in contents:
        chosen = surfaces[TYPE_OF_KIND[content.kind]]
        for platform in (FACEBOOK, INSTAGRAM):
            surface = STORY[platform]
            mode = chosen.get(surface)
            if mode is None or platform not in clients or platform not in content.feed:
                continue
            if platform in refused:
                continue
            step = _verify_auto if mode == AUTO else _one
            try:
                if platform in content.hand_closed:
                    if now() - content.feed[platform].live_at > STORY_POST_WINDOW:
                        continue  # closed long ago: past the story window, never read or noted
                    resolved = _resolve_hand_closed(conn, content, platform, clients[platform])
                    if resolved is None:
                        result.held.append(
                            f"{content.key} {surface}: live {platform} post not found in the "
                            "account's recent feed; story not posted yet"
                        )
                        continue
                    content = resolved
                step(conn, content, platform, clients[platform], alert, now, result)
                _clear_error(conn, content.key, surface)
            except Exception as exc:  # noqa: BLE001 -- one story never stops the others
                if is_auth_blocked(exc):
                    refused.add(platform)
                    if pause is not None:
                        pause(platform, exc)
                    result.held.append(
                        f"{platform}: access token refused ({exc}); no {platform} story "
                        "this pass" + (", platform paused" if pause is not None else "")
                    )
                    continue
                _held_error(conn, content.key, surface, exc, alert, result, now)
    return result


def _held_error(conn, key, surface, exc, alert, result, now) -> None:
    """A story step that raised: held and asked again on the next pass; the second
    failure in a row is one alert."""
    what = f"{type(exc).__name__}: {exc}"
    result.held.append(f"{key} {surface}: held ({what}); asked again on the next story pass")
    try:
        with conn:
            first = conn.execute(
                "INSERT OR IGNORE INTO meta_surface_alerts VALUES (?,?,?,?)",
                (key, surface, ERROR_SEEN, _iso(now())),
            ).rowcount
    except sqlite3.Error:  # the ledger itself is unreadable: say it now
        first = 0
    if not first:
        _alert_once(
            conn, key, surface, "story_error",
            f"{key} {surface}: story step failed twice in a row ({what}); no story "
            "posted yet, asked again on the next story pass",
            alert, result, now(), prefix=FAILED_PREFIX,
        )  # fmt: skip


def _clear_error(conn, key, surface) -> None:
    with conn:
        conn.execute(
            "DELETE FROM meta_surface_alerts WHERE content_key=? AND surface=? AND kind=?",
            (key, surface, ERROR_SEEN),
        )


def _resolve_hand_closed(conn, content, platform, client) -> Optional[Content]:
    """``content`` with ``platform``'s feed post replaced by the live post read from
    the account (its real id and time), or None when the feed shows none. A story
    already settled needs no read."""
    mark = recorded(conn, content.key, STORY[platform])
    rest = tuple(p for p in content.hand_closed if p != platform)
    if mark and mark["state"] in AUTO_FINAL + FINAL:
        return replace(content, hand_closed=rest)
    posts = client.read_feed(content.kind)
    ids = set(feed_matches(content, platform, posts))
    live = [
        p for p in posts
        if str(p.get("id") or "") in ids and isinstance(p.get("created"), datetime)
    ]  # fmt: skip
    if not live:
        return None
    post = min(live, key=lambda p: p["created"])
    feed = {**content.feed, platform: FeedPost(str(post["id"]), post["created"])}
    return replace(content, feed=feed, hand_closed=rest)


def _auto_stories(conn, content, platform, stories) -> List[str]:
    """The stories that are Meta's own for this content: its media is the feed
    post, or it appeared right when the feed post went live and is no other
    content's."""
    surface, feed = STORY[platform], content.feed[platform]
    found = []
    for story in stories:
        sid = str(story.get("id") or "")
        created = story.get("created")
        if not sid or _claimed_elsewhere(conn, sid, surface, content.key):
            continue
        media = str(story.get("media_id") or "")
        timely = isinstance(created, datetime) and (
            feed.live_at - CLOCK_SKEW <= created <= feed.live_at + AUTO_SHARE_WINDOW
        )
        if timely or (media and media in (feed.post_id, feed.post_id.split("_")[-1])):
            found.append(sid)
    return found


def _crosspost_check(conn, content, platform, posts, alert, now, result) -> None:
    """A second feed post of this content on ``platform`` (Business Suite shows
    it "Crossposted") is one loud line and one push; nothing is deleted."""
    copies = crossposted_copies(content, platform, posts)
    if copies:
        _alert_once(
            conn, content.key, FEED[platform], "crossposted",
            f"Crossposted copy detected: {content.key} has {len(copies)} extra {platform} feed "
            f"post(s) ({', '.join(copies[:3])}). " + AUTO_SHARE_HINT, alert, result, now(),
        )  # fmt: skip


def _verify_auto(conn, content, platform, client, alert, now, result) -> None:
    """A story Meta makes by itself (Facebook's card for a reel): never posted
    here. Exactly one seen is recorded; none or several is pushed once; no read
    before the story window closes is recorded ``auto, unverified``."""
    surface, feed = STORY[platform], content.feed[platform]
    note = _noter(conn, content.key, surface, now)
    mark = recorded(conn, content.key, surface)
    if mark and (
        mark["state"] == CONTAINER or (mark["state"] == LIVE and mark.get("source") == NOT_SEEN)
    ):  # the pipeline's own fallback story, still being finished or read back
        return _one(conn, content, platform, client, alert, now, result)
    if mark and mark["state"] in AUTO_FINAL + FINAL:
        return
    elapsed = now() - feed.live_at
    stories = None
    if callable(getattr(type(client), "read_stories", None)):
        try:
            stories = client.read_stories()
        except Exception as exc:  # noqa: BLE001 -- a failed read is retried
            if is_auth_blocked(exc):
                raise
            if elapsed <= STORY_POST_WINDOW:
                result.held.append(f"{content.key} {surface}: auto story not yet checked ({exc})")
                return
    if stories is None:
        note(AUTO_UNVERIFIED, source="auto, unverified")
        result.held.append(
            f"{content.key} {surface}: Meta's own story, auto, unverified (no read of the "
            "Page's stories); the pipeline posts none"
        )
        return
    ours = _auto_stories(conn, content, platform, stories)
    if len(ours) < 2 and elapsed < AUTO_SHARE_WINDOW:
        result.waiting += 1  # Meta may still be making it
        return
    if not ours:
        # Owner, 2026-12-04: every reel gets its Facebook story. Meta's own card did not
        # come within the grace period, so the pipeline posts it once (``_one`` re-reads
        # the stories before the request, so an auto story that is there is never doubled).
        return _one(conn, content, platform, client, alert, now, result)
    try:  # the feed is still checked for a crossposted copy; a failed read skips only this
        _crosspost_check(
            conn, content, platform, client.read_feed(content.kind), alert, now, result
        )
    except Exception as exc:  # noqa: BLE001
        if is_auth_blocked(exc):
            raise
        result.held.append(f"{content.key} {FEED[platform]}: crosspost check not run ({exc})")
    if len(ours) == 1:
        note(AUTO_VERIFIED, ours[0], "auto, verified")
        result.already_live += 1
        return
    what = (
        f"{len(ours)} {platform} stories ({', '.join(ours[:3])})"
        if ours
        else f"no {platform} story"
    )
    note(AUTO_WRONG, source=f"auto: {what}")
    _alert_once(
        conn, content.key, surface, "auto_count",
        f"{content.key}: Meta should add exactly one {platform} story by itself; "
        f"{what} appeared. The pipeline posted none and deleted nothing.",
        alert, result, now(), prefix="META STORY CHECK",
    )  # fmt: skip


def _one(conn, content, platform, client, alert, now, result) -> None:
    surface, feed = STORY[platform], content.feed[platform]
    note = _noter(conn, content.key, surface, now)
    mark = recorded(conn, content.key, surface)
    if mark and mark["state"] == CONTAINER:
        return _resume(conn, content, surface, client, mark, now, result, alert)
    if mark and mark["state"] == LIVE and mark.get("source") == NOT_SEEN:
        return _verify_posted(conn, content, surface, client, mark, alert, now, result)
    if mark and mark["state"] in FINAL:
        if mark["state"] in (UNCONFIRMED, RESERVED):
            # Asked once and the answer was lost: never asked again by itself.
            found = story_match(conn, content, platform, client.read_stories())
            if found:
                note(LIVE, found.post_id, found.source)
                return
            result.held.append(
                f"{content.key} {surface}: a story request's answer was lost and no story "
                "reads back; not sent again (check the account)"
            )
            stale = now() - (_when(mark.get("noted_at")) or now()) >= VERIFY_WINDOW
            if mark["state"] == UNCONFIRMED or stale:  # a fresh reservation: a pass is on it
                _alert_once(
                    conn, content.key, surface, "story_lost",
                    f"{content.key} {surface}: a story request's answer was lost and no story "
                    "reads back; not sent again (check the account)",
                    alert, result, now(), prefix=FAILED_PREFIX,
                )  # fmt: skip
        return
    if now() - feed.live_at > STORY_POST_WINDOW:
        note(MISSED, None, "feed post live too long ago; story not posted")
        result.held.append(
            f"{content.key} {surface}: feed post went live over {STORY_POST_WINDOW} ago; story not posted"
        )
        return
    # Reserve-time check: the surface itself, then the feed for a crossposted copy.
    if _found_live(conn, content, platform, client, alert, now, result):
        return
    _crosspost_check(conn, content, platform, client.read_feed(content.kind), alert, now, result)
    if not _reserve(conn, content.key, surface, now()):
        return  # another pass holds it
    # Claim-time check, a fresh read, right before the one request.
    if _found_live(conn, content, platform, client, alert, now, result):
        return
    try:
        for ask in (1, 2):  # one immediate retry when a request made nothing
            try:
                if callable(getattr(type(client), "start_story", None)):
                    container = client.start_story(content)
                    note(CONTAINER, container, "container created", tries=0)
                    mark = recorded(conn, content.key, surface)
                    return _resume(conn, content, surface, client, mark, now, result, alert)
                story_id = client.publish_story(content)
                break
            except StoryNotSentError as exc:
                if exc.permanent or not exc.again_now or ask == 2:
                    raise
                result.held.append(f"{content.key} {surface}: not sent ({exc}); asked once more")
    except StoryNotSentError as exc:
        _not_sent(conn, content, surface, exc, now, result, alert, tries=2 if exc.again_now else 1)
        return
    except Exception as exc:  # noqa: BLE001 -- the answer was lost: never retried by itself
        if is_auth_blocked(exc):  # refused, so nothing was made: asked again once it works
            _release(conn, content.key, surface)
            raise
        note(UNCONFIRMED, None, f"answer lost: {type(exc).__name__}")
        result.held.append(
            f"{content.key} {surface}: request sent, answer lost ({exc}); not sent again"
        )
        return
    _posted(conn, content, surface, client, story_id, alert, now, result)


def _found_live(conn, content, platform, client, alert, now, result) -> bool:
    found = story_match(conn, content, platform, client.read_stories())
    if not found:
        return False
    _set(conn, content.key, found.surface, ALREADY_LIVE, found.post_id, found.source, now=now())
    result.already_live += 1
    if found.unattributed:
        _alert_once(
            conn, content.key, found.surface, "auto_story",
            f"{content.key}: a {platform} story appeared with the feed post that the pipeline "
            f"did not post ({found.post_id}); not posting another. " + AUTO_SHARE_HINT,
            alert, result, now(),
        )  # fmt: skip
    return True


def _posted(conn, content, surface, client, story_id, alert, now, result) -> None:
    """The story was made: recorded, then read back on the surface."""
    _set(conn, content.key, surface, LIVE, story_id, NOT_SEEN, now=now())
    result.posted += 1
    _verify_posted(
        conn, content, surface, client, recorded(conn, content.key, surface), alert, now, result
    )


def _verify_posted(conn, content, surface, client, mark, alert, now, result) -> None:
    """A story the pipeline posted, read back: seen is ``verified``; not seen within
    :data:`VERIFY_WINDOW` of posting is one alert (read again on later passes)."""
    story_id = str(mark.get("post_id") or "")
    try:
        seen = story_id in [str(s.get("id") or "") for s in client.read_stories()]
    except Exception as exc:  # noqa: BLE001 -- unread: checked again on a later pass
        if is_auth_blocked(exc):
            raise
        seen = False
    if seen:
        _set(conn, content.key, surface, LIVE, story_id, VERIFIED, now=now())
        return
    if now() - (_when(mark.get("noted_at")) or now()) < VERIFY_WINDOW:
        result.waiting += 1
        return
    _alert_once(
        conn, content.key, surface, "story_unseen",
        f"{content.key} {surface}: story {story_id} was posted over {VERIFY_WINDOW} ago and "
        "does not read back on the surface",
        alert, result, now(), prefix=FAILED_PREFIX,
    )  # fmt: skip


def _not_sent(conn, content, surface, exc, now, result, alert=None, tries=1) -> None:
    """Nothing was made. Refused for good (a photo with neither a public address
    nor its approved file, a Facebook video story outside 3 to 60 s) or failed (``tries`` asks this pass):
    one alert, named with its cause. A failure that may pass is released, so the
    next story pass (``dispatch-queue``, photo posts and reels alike) asks again."""
    note = _noter(conn, content.key, surface, now)
    if exc.permanent:
        note(REFUSED, source=str(exc)[:300])
    else:  # nothing was created: the next pass may ask again
        _release(conn, content.key, surface)
    result.held.append(f"{content.key} {surface}: not sent ({exc})")
    if alert is not None:
        _alert_once(
            conn, content.key, surface, "story_failed",
            f"{content.key} {surface}: not posted: {exc}"
            + (
                ""
                if exc.permanent
                else f" (failed {'twice' if tries > 1 else 'once'}; asked again on the next "
                "story pass)"
            ),
            alert, result, now(), prefix=FAILED_PREFIX,
        )  # fmt: skip


def _release(conn, key, surface) -> None:
    with conn:
        conn.execute(
            "DELETE FROM meta_surface_posts WHERE content_key=? AND surface=?", (key, surface)
        )


def _resume(conn, content, surface, client, mark, now, result, alert=None) -> None:
    note = _noter(conn, content.key, surface, now)
    retry = _when(mark.get("retry_after"))
    if retry and now() < retry:
        result.waiting += 1
        return
    try:
        story_id = client.finish_story(mark["post_id"])
    except StoryPendingError:
        tries = int(mark.get("tries") or 0) + 1
        if tries >= CONTAINER_TRIES:
            note(REFUSED, None, "container never finished processing")
            result.held.append(
                f"{content.key} {surface}: story container never finished; not posted"
            )
            if alert is not None:
                _alert_once(
                    conn, content.key, surface, "story_failed",
                    f"{content.key} {surface}: not posted: the story container never "
                    f"finished processing ({tries} reads); not asked again",
                    alert, result, now(), prefix=FAILED_PREFIX,
                )  # fmt: skip
            return
        later = _iso(now() + CONTAINER_RETRY_AFTER * tries)
        note(CONTAINER, None, "container processing", tries=tries, retry_after=later)
        result.waiting += 1
        return
    except StoryNotSentError as exc:
        _not_sent(conn, content, surface, exc, now, result, alert)
        return
    except Exception as exc:  # noqa: BLE001
        if is_auth_blocked(exc):  # the container stays, resumed once the token works
            raise
        note(UNCONFIRMED, None, f"publish answer lost: {type(exc).__name__}")
        result.held.append(
            f"{content.key} {surface}: story publish answer lost ({exc}); not sent again"
        )
        return
    _posted(conn, content, surface, client, story_id, alert, now, result)


def content_key(row: Mapping[str, Any]) -> str:
    """The ledger key of a delivery row's content: its project (a day reel's or a
    media-bridge job's own key), with the record's index when it is not the first."""
    index = int(row.get("short_index") or 0)
    return str(row["project_name"]) + (f"#{index}" if index else "")


def photo_story_step(
    conn: sqlite3.Connection,
    platform: str,
    *,
    client: Any,
    alert: Callable[[str], None],
    image_url: Optional[Callable[[Mapping[str, Any]], Optional[str]]] = None,
    surfaces: Optional[Mapping[str, Mapping[str, str]]] = None,
    now: Optional[Callable[[], datetime]] = None,
    pause: Optional[Callable[[str, BaseException], Any]] = None,
    image_file: Optional[Callable[[Mapping[str, Any]], Optional[Path]]] = None,
) -> Callable[[Mapping[str, Any], Mapping[str, Any]], StoryResult]:
    """The story step a photo delivery runs once its feed post is confirmed live
    (``instagram_photo_delivery``, ``facebook_photo_delivery``,
    ``facebook_photo_set_delivery``: their ``story=`` argument). Owner, 2026-12-04:
    every photo post reaches its platform's story too, posted by the pipeline, never
    by hand. Called as ``step(row, request, post_id="")`` with the published delivery row and
    the attempt's request snapshot; the story shows the post's first photo, from
    the request's ``image_urls`` when it has them, else ``image_url(row)`` (the
    public copy the caller hosts). ``image_file(row)`` names the approved first
    photo's file: with no public address, a Facebook story uploads its bytes,
    checked against the request's approved ``media_sha256`` (or the first of
    ``media_sha256s``); an Instagram story still needs the address. ``post_id`` is the feed post's Graph id when the row
    keeps something else (Instagram keeps the permalink). :func:`post_stories` decides: posted once,
    never twice (the recorded mark, then the surface itself is read). The post is
    first recorded (:func:`enroll_photo`), so the recurring story pass
    (:func:`photo_contents`, run by ``dispatch-queue`` beside the reels) reads the
    story back, asks again after a failure, and alerts, as it does for a reel."""

    def photo(row, request, feed):
        urls = [u for u in (request.get("image_urls") or ()) if isinstance(u, str)]
        url = urls[0] if urls else (image_url(row) if image_url is not None else None)
        caption = str(request.get("caption") or "")
        path = image_file(row) if image_file is not None else None
        shas = [s for s in (request.get("media_sha256s") or ()) if isinstance(s, str)]
        sha = request.get("media_sha256") or (shas[0] if shas else None)
        return Content(
            key=content_key(row),
            kind="photo",
            feed=feed,
            match_texts=(caption,) if caption else (),
            image_url=url,
            image_path=Path(path) if path else None,
            image_sha256=str(sha) if path and sha else None,
        )

    return _feed_story_step(
        conn, platform, "photo post", photo, enroll_photo,
        client=client, alert=alert, surfaces=surfaces, now=now, pause=pause,
    )  # fmt: skip


def reel_story_step(
    conn: sqlite3.Connection,
    platform: str,
    *,
    client: Any,
    alert: Callable[[str], None],
    video: Optional[Callable[[Mapping[str, Any]], Optional[Tuple[Path, float]]]] = None,
    surfaces: Optional[Mapping[str, Mapping[str, str]]] = None,
    now: Optional[Callable[[], datetime]] = None,
    pause: Optional[Callable[[str, BaseException], Any]] = None,
) -> Callable[[Mapping[str, Any], Mapping[str, Any]], StoryResult]:
    """The story step a reel delivery runs once its reel is confirmed live
    (``facebook_reel_delivery``: its ``story=`` argument; the media bridge's
    reels). Owner, 2026-12-04: reels reach the stories as photo posts do, never by
    hand. Called as :func:`photo_story_step`'s step is, with the request's
    ``caption`` and ``media_sha256`` (the approved reel's). ``video(row)`` gives the
    reel's file and its length in seconds, for a story the pipeline posts itself;
    without it no video story can be posted (refused once, with one alert). The
    brand's ``surfaces: reel:`` decide as for any reel: Facebook's story is Meta's
    own card, checked, and posted from the reel's file only when none came. The
    reel is first recorded (:func:`enroll_reel`), so the recurring story pass
    (:func:`reel_contents`) checks it again, reads it back and alerts."""

    def reel(row, request, feed):
        found = video(row) if video is not None else None
        path, seconds = found if found else (None, None)
        caption = str(request.get("caption") or "")
        return Content(
            key=content_key(row),
            kind="video",
            feed=feed,
            match_texts=(caption,) if caption else (),
            video_path=Path(path) if path else None,
            video_seconds=float(seconds) if seconds is not None else None,
            video_sha256=str(request.get("media_sha256") or "") or None,
        )

    return _feed_story_step(
        conn, platform, "reel", reel, enroll_reel,
        client=client, alert=alert, surfaces=surfaces, now=now, pause=pause,
    )  # fmt: skip


def _feed_story_step(conn, platform, what, build, enroll, *, client, alert, surfaces, now, pause):
    """A delivery's ``story=`` step: ``build(row, request, feed)`` names the content,
    ``enroll`` records it for the recurring pass, then :func:`post_stories` runs."""
    clock = now or (lambda: datetime.now(timezone.utc))
    chosen = surfaces if surfaces is not None else brand_surfaces()

    def step(row: Mapping[str, Any], request: Mapping[str, Any], post_id: str = "") -> StoryResult:
        live = _when(str(row.get("published_at") or ""))
        post_id = str(post_id or row.get("platform_post_id") or "")
        if live is None or not post_id:
            result = StoryResult()
            result.held.append(f"{content_key(row)}: {what} not confirmed; no story yet")
            return result
        content = build(row, request, {platform: FeedPost(post_id, live)})
        try:
            enroll(conn, content, platform, clock())
        except Exception as exc:  # noqa: BLE001 -- not recorded: no later pass will ask
            alert(
                f"{FAILED_PREFIX}: {content.key} {STORY[platform]}: the {what} was not "
                f"recorded for the story pass ({type(exc).__name__}: {exc}); no story posted"
            )
            raise
        return post_stories(
            conn,
            [content],
            surfaces=chosen,
            clients={platform: client},
            alert=alert,
            now=clock,
            pause=pause,
        )

    return step


def enroll_photo(conn: sqlite3.Connection, content: Content, platform: str, now: datetime) -> None:
    """Record a confirmed photo post for the recurring story pass: what its story
    needs (feed post, first photo's public address or its approved file and
    sha256, caption). A later call keeps a photo address or file already known."""
    init_ledger(conn)
    feed = content.feed[platform]
    caption = content.match_texts[0] if content.match_texts else ""
    path = str(content.image_path) if content.image_path else None
    with conn:
        conn.execute(
            "INSERT INTO meta_story_photos (content_key, platform, post_id, live_at, image_url, "
            "caption, noted_at, image_path, image_sha256) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(content_key, platform) DO "
            "UPDATE SET post_id=excluded.post_id, live_at=excluded.live_at, "
            "image_url=COALESCE(excluded.image_url, image_url), caption=excluded.caption, "
            "noted_at=excluded.noted_at, image_path=COALESCE(excluded.image_path, image_path), "
            "image_sha256=COALESCE(excluded.image_sha256, image_sha256)",
            (content.key, platform, feed.post_id, _iso(feed.live_at), content.image_url,
             caption, _iso(now), path, content.image_sha256),
        )  # fmt: skip


def photo_contents(conn: sqlite3.Connection, now: datetime) -> List[Content]:
    """The recorded photo posts (:func:`enroll_photo`) whose feed post went live
    within :data:`STORY_LIFETIME`, one :class:`Content` per post and platform, for
    the recurring story pass. A story already settled costs no request there: the
    ledger mark answers first."""
    init_ledger(conn)
    rows = conn.execute(
        "SELECT content_key, platform, post_id, live_at, image_url, caption, image_path, "
        "image_sha256 FROM meta_story_photos ORDER BY live_at"
    ).fetchall()
    contents = []
    for key, platform, post_id, live_at, image_url, caption, path, sha256 in (
        tuple(r) for r in rows
    ):
        live = _when(live_at)
        if live is None or now - live > STORY_LIFETIME or platform not in STORY:
            continue
        contents.append(
            Content(
                key=key,
                kind="photo",
                feed={platform: FeedPost(str(post_id), live)},
                match_texts=(caption,) if caption else (),
                image_url=image_url or None,
                image_path=Path(path) if path else None,
                image_sha256=sha256 or None,
            )
        )
    return contents


def enroll_reel(conn: sqlite3.Connection, content: Content, platform: str, now: datetime) -> None:
    """Record a confirmed reel for the recurring story pass: its feed post, its
    file, length and sha256, and its caption. A later call keeps a file already known."""
    init_ledger(conn)
    feed = content.feed[platform]
    caption = content.match_texts[0] if content.match_texts else ""
    path = str(content.video_path) if content.video_path else None
    with conn:
        conn.execute(
            "INSERT INTO meta_story_reels (content_key, platform, post_id, live_at, video_path, "
            "video_seconds, video_sha256, caption, noted_at) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(content_key, platform) DO UPDATE SET post_id=excluded.post_id, "
            "live_at=excluded.live_at, video_path=COALESCE(excluded.video_path, video_path), "
            "video_seconds=COALESCE(excluded.video_seconds, video_seconds), "
            "video_sha256=COALESCE(excluded.video_sha256, video_sha256), "
            "caption=excluded.caption, noted_at=excluded.noted_at",
            (content.key, platform, feed.post_id, _iso(feed.live_at), path,
             content.video_seconds, content.video_sha256, caption, _iso(now)),
        )  # fmt: skip


def reel_contents(conn: sqlite3.Connection, now: datetime) -> List[Content]:
    """The recorded reels (:func:`enroll_reel`) whose feed post went live within
    :data:`STORY_LIFETIME`, one :class:`Content` per reel and platform, for the
    recurring story pass (the media bridge runs it over its own queue). A story
    already settled costs no request there: the ledger mark answers first."""
    init_ledger(conn)
    rows = conn.execute(
        "SELECT content_key, platform, post_id, live_at, video_path, video_seconds, "
        "video_sha256, caption FROM meta_story_reels ORDER BY live_at"
    ).fetchall()
    contents = []
    for key, platform, post_id, live_at, path, seconds, sha256, caption in (tuple(r) for r in rows):
        live = _when(live_at)
        if live is None or now - live > STORY_LIFETIME or platform not in STORY:
            continue
        contents.append(
            Content(
                key=key,
                kind="video",
                feed={platform: FeedPost(str(post_id), live)},
                match_texts=(caption,) if caption else (),
                video_path=Path(path) if path else None,
                video_seconds=float(seconds) if seconds is not None else None,
                video_sha256=sha256 or None,
            )
        )
    return contents


def story_after_publish(step, row, request, post_id: str = "") -> Optional[StoryResult]:
    """Run a delivery's ``story=`` step after its feed post is confirmed. Never
    changes the delivery: a failure is logged and the post stays published; the
    recorded post is asked again by the next story pass (:func:`photo_contents`,
    :func:`reel_contents`)."""
    if step is None:
        return None
    try:
        result = step(row, request, post_id)
    except Exception as exc:  # noqa: BLE001 -- the feed post is live whatever the story does
        if is_auth_blocked(exc):  # post_stories pauses the platform through its ``pause``
            log.warning("photo story: access token refused for delivery %s", row.get("id"))
        else:
            log.exception(
                "photo story step failed for delivery %s; the next story pass asks again",
                row.get("id"),
            )
        return None
    for line in result.held:
        log.info("photo story: %s", line)
    return result


def share_story(
    conn: sqlite3.Connection,
    content: Content,
    platform: str,
    *,
    client: Any,
    alert: Callable[[str], None],
    now: Callable[[], datetime],
    apply: bool = False,
) -> str:
    """Share one live post or reel to its ``platform`` story, by the pipeline (the
    repair path, ``gomoveshift queue share-story``; never a hand post). The surface
    is read first: a story already there is recorded and nothing is posted. Without
    ``apply`` nothing is posted or recorded. A past refused, missed or lost mark does
    not stop it, since the read is the check. Returns one line saying what happened."""
    init_ledger(conn)
    surface, line = STORY[platform], f"{content.key} {STORY[platform]}"
    mark = recorded(conn, content.key, surface)
    if mark and mark["state"] in (LIVE, ALREADY_LIVE, AUTO_VERIFIED, CONTAINER):
        return f"{line}: already {mark['state']} ({mark.get('post_id') or '-'}); nothing posted"
    if mark and mark["state"] == RESERVED and now() - _when(mark["noted_at"]) < VERIFY_WINDOW:
        return f"{line}: a story pass holds it right now; nothing posted"
    found = story_match(conn, content, platform, client.read_stories())
    if found:
        if apply:
            _set(conn, content.key, surface, ALREADY_LIVE, found.post_id, found.source, now=now())
        return f"{line}: already live ({found.post_id}); nothing posted"
    if not apply:
        return f"{line}: no story there; would post it (dry run, --apply posts it)"
    _release(conn, content.key, surface)
    result = StoryResult()
    _one(conn, content, platform, client, alert, now, result)
    mark = recorded(conn, content.key, surface) or {}
    tail = "; ".join(result.held + result.alerts)
    state = f"{mark.get('state') or 'not posted'} ({mark.get('post_id') or '-'})"
    return f"{line}: {state}" + (f"; {tail}" if tail else "")
