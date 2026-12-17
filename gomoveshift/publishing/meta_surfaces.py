"""Every post and reel lands exactly once on each Meta surface the brand lists.

The four surfaces are the Facebook feed, the Instagram feed, the Facebook story
and the Instagram story (owner, 2026-12-04). ``surfaces:`` in ``brand.yaml``
says, per content type, which the pipeline posts (``pipeline``) and which Meta
makes by itself (``auto``). The default: a photo post's four are all the
pipeline's; a reel's Facebook story is Facebook's own card (it adds one for
every Facebook reel, pipeline-posted ones included), so it is never posted here,
only checked to have appeared exactly once (``/{page}/stories``).

A story goes out only after its feed post on the same platform is confirmed
live, with one exception: a photo posted to the Facebook feed alone (a media-bridge
Picker photo) gets its Instagram story too, authorized by that confirmed Facebook
post and showing its public Facebook copy (:class:`CopiedPhotoStory`).

Exactly one story per platform per approved photo: a story with the approved
photo's sha256 claims ``(sha256, surface)`` in ``meta_story_assets`` (a primary
key) together with its reservation, before any request. Another content holding
that claim, whatever its state (pending, unknown or live), refuses the story
(``duplicate``, said once); after posting, the story is read back and exactly one
story of that content must be there. Before each story request, at reserve and again at claim, this module
looks for the content on that surface: the recorded mark first, then a read of
the surface itself (``/{page}/stories`` and ``/{ig}/stories``). A match is
recorded ``already_live`` and nothing is posted.

A failure is classed by whether the publish call was made (owner, 2026-12-06:
"ensure the retries" and "no duplicates"). Anything that fails before it (an
unpublished photo upload, a container, a container status or quota read, a rate
limit) made nothing public: :class:`StoryNotSentError`, asked again within
:data:`STORY_POST_WINDOW` (a rate limit after a backoff, :data:`RETRY_FIRST`
doubling to :data:`RETRY_LONGEST`, or Meta's own wait when longer). Only a
failure of the publish call itself is ``unconfirmed``
(:class:`StoryPublishUnknownError`): never re-posted blindly, it is settled by
reading the account (the container's own status for Instagram, else the live
stories since the attempt) once :data:`VERIFY_WINDOW` has passed, and posted
again only when the account shows no story from that attempt.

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
from urllib.parse import urlsplit

import yaml

from gomoveshift.publishing.meta_graph import is_throttled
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
#: Meta keeps a story 24 h, so a read inside 24 h of the feed post going live sees
#: every story made since: a story is posted, automatically or by
#: ``queue share-story --apply``, only this long after its feed post went live.
#: Past it, a story could have come and gone unseen, so none is posted: the owner is
#: told. The one story window; nothing else here names a second.
STORY_POST_WINDOW = timedelta(hours=24)
#: The caption's first words identify a feed post; tags may differ.
MATCH_CHARS, MIN_MATCH_CHARS = 100, 20
#: A posted story not read back on the surface this long after it was posted is an alert.
VERIFY_WINDOW = timedelta(minutes=30)
#: ``source`` of a pipeline story read back on the surface, and of one not seen yet.
VERIFIED, NOT_SEEN = "posted by the pipeline, verified", "posted by the pipeline, not yet seen"
#: An Instagram container whose status says PUBLISHED, its story not yet found on the
#: account (the status read gives the container's id, not surely the story's): looked
#: for again on later passes; recorded with the container id until then.
CONTAINER_UNSEEN = "Instagram container published, its story not yet read back"
UNSEEN = (NOT_SEEN, CONTAINER_UNSEEN)
#: Prefix of the alert line (journal and push) for a story that did not go out.
FAILED_PREFIX = "META STORY FAILED"
#: The recurring story pass (``dispatch-queue``) keeps a recorded post this long
#: after its feed post went live: the story window, then a short follow-up in which a
#: story still not confirmed is recorded missed and said once. Then it is let go.
STORY_LIFETIME = STORY_POST_WINDOW + timedelta(hours=2)
#: ``meta_surface_alerts`` kind marking one failed story step: the next one alerts.
ERROR_SEEN = "story_error_seen"
#: Container still processing: read again on a later pass, at most this often.
CONTAINER_TRIES = 12
CONTAINER_RETRY_AFTER = timedelta(minutes=5)
#: A story not sent for a reason that passes (a rate limit; a container whose read
#: failed) is asked again after this, doubling each time up to RETRY_LONGEST, or
#: after Meta's own wait (``Retry-After``, ``estimated_time_to_regain_access``)
#: when that is longer; inside STORY_POST_WINDOW only. After RETRY_BUDGET tries it
#: is said once (no other route posts a story) and still asked every RETRY_LONGEST.
RETRY_FIRST = timedelta(minutes=5)
RETRY_LONGEST = timedelta(hours=1)
RETRY_BUDGET = 6
#: An attempt whose answer was lost made at most one story, created between this
#: long before the lost mark and now (a publish request runs at most
#: ``meta_graph.GRAPH_TIMEOUT``): any story there not another content's is taken
#: to be it, so nothing is posted again.
LOST_LOOKBACK = timedelta(minutes=15)
#: A live feed post with no confirmed story on a platform this long after it went
#: live is said once (:func:`story_gaps`).
STORY_CONFIRM_GRACE = timedelta(hours=1)

RESERVED, CONTAINER, LIVE = "reserved", "container", "live"
#: Not sent for a reason that passes (a rate limit): asked again after ``retry_after``.
THROTTLED = "throttled"
ALREADY_LIVE, UNCONFIRMED, REFUSED, MISSED = "already_live", "unconfirmed", "refused", "missed"
#: The same approved photo's story on this surface is another content's: never posted.
DUPLICATE = "duplicate"
#: Meta's own story: one seen (``auto_verified``), none or several (``auto_wrong``,
#: pushed), or no read possible before the window closed (``auto_unverified``).
AUTO_VERIFIED, AUTO_WRONG, AUTO_UNVERIFIED = "auto_verified", "auto_wrong", "auto_unverified"
#: Marks that stop any further request for that content on that surface.
FINAL = (LIVE, ALREADY_LIVE, UNCONFIRMED, REFUSED, MISSED, RESERVED, DUPLICATE)
AUTO_FINAL = (AUTO_VERIFIED, AUTO_WRONG, AUTO_UNVERIFIED)

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta_surface_posts (
    content_key TEXT NOT NULL, surface TEXT NOT NULL, state TEXT NOT NULL,
    post_id TEXT, source TEXT NOT NULL DEFAULT '', tries INTEGER NOT NULL DEFAULT 0,
    retry_after TEXT, noted_at TEXT NOT NULL, retries INTEGER NOT NULL DEFAULT 0,
    started_at TEXT,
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
CREATE TABLE IF NOT EXISTS meta_story_assets (
    sha256 TEXT NOT NULL, surface TEXT NOT NULL, content_key TEXT NOT NULL,
    noted_at TEXT NOT NULL, PRIMARY KEY (sha256, surface)
);
CREATE TABLE IF NOT EXISTS meta_story_copies (
    content_key TEXT NOT NULL, platform TEXT NOT NULL, story_from TEXT NOT NULL,
    source_photo_id TEXT, noted_at TEXT NOT NULL, PRIMARY KEY (content_key, platform)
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
    have = {row[1] for row in conn.execute("PRAGMA table_info(meta_surface_posts)")}
    if "retries" not in have:  # the backoff count, added after the table shipped
        with conn:
            conn.execute(
                "ALTER TABLE meta_surface_posts ADD COLUMN retries INTEGER NOT NULL DEFAULT 0"
            )
    if "started_at" not in have:  # when an Instagram container was made, added later
        with conn:
            conn.execute("ALTER TABLE meta_surface_posts ADD COLUMN started_at TEXT")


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


def _reserve(conn, key, surface, now, asset: Optional[str] = None) -> bool:
    """Claim the surface for this content; False when any mark already exists (a
    ``throttled`` one, whose wait is over, is taken back), or when ``asset`` (the
    approved photo's sha256) is already claimed on this surface by another
    content. The asset claim and the reservation are one transaction: a crash
    leaves both or neither."""
    with conn:
        if asset:
            conn.execute(
                "INSERT OR IGNORE INTO meta_story_assets (sha256, surface, content_key, noted_at) "
                "VALUES (?,?,?,?)",
                (asset, surface, key, _iso(now)),
            )
            if _asset_owner(conn, asset, surface) != key:
                return False
        cursor = conn.execute(
            "INSERT OR IGNORE INTO meta_surface_posts (content_key, surface, state, source, noted_at) "
            "VALUES (?,?,?,?,?)",
            (key, surface, RESERVED, "reserved before the request", _iso(now)),
        )
        if cursor.rowcount != 1:  # a throttled story whose wait is over: this pass takes it
            cursor = conn.execute(
                "UPDATE meta_surface_posts SET state=?, source=?, retry_after=NULL, noted_at=? "
                "WHERE content_key=? AND surface=? AND state=?",
                (RESERVED, "reserved before the request", _iso(now), key, surface, THROTTLED),
            )
    return cursor.rowcount == 1


def _asset(content: "Content") -> Optional[str]:
    """The approved photo's sha256 a story of ``content`` is keyed on, if known."""
    sha = content.image_sha256 if content.kind == "photo" else None
    return sha if isinstance(sha, str) and len(sha) == 64 else None


def _asset_owner(conn, asset: str, surface: str) -> Optional[str]:
    row = conn.execute(
        "SELECT content_key FROM meta_story_assets WHERE sha256=? AND surface=?", (asset, surface)
    ).fetchone()
    return str(row[0]) if row else None


def _free_asset(conn, key, surface) -> None:
    """Nothing was made for ``key`` on ``surface``: its photo's claim there is let go."""
    with conn:
        conn.execute(
            "DELETE FROM meta_story_assets WHERE surface=? AND content_key=?", (surface, key)
        )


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
    #: A story whose feed post is on another platform (``facebook``): ``feed`` holds
    #: that post under this story's platform. A Picker photo is posted to the
    #: Facebook feed alone; its Instagram story is authorized by that confirmed post
    #: and shows its public Facebook copy (``source_photo_id``, its Graph photo id).
    story_from: Optional[str] = None
    source_photo_id: Optional[str] = None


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


def _is_one_of(pid: str, ids: Iterable[str]) -> bool:
    return any(pid == i or i.endswith("_" + pid) for i in ids if pid and i)


def crossposted_copies(
    content: Content,
    platform: str,
    posts: Iterable[Mapping[str, Any]],
    ours: Iterable[str] = (),
) -> List[str]:
    """Feed posts carrying this content that this pipeline did not post: Meta's
    auto-share made them ("Crossposted" in Business Suite). A post is the
    pipeline's own when its id, or the video it attaches (``media_id``: a reel's
    Page-feed entry), is this content's feed post or one of ``ours`` (every feed
    post the pass's contents recorded, so two posts with one caption never flag
    each other)."""
    posts = list(posts)
    own = content.feed.get(platform)
    mine = {*ours, *([own.post_id] if own else [])}
    media = {str(p.get("id") or ""): str(p.get("media_id") or "") for p in posts}
    return [
        pid
        for pid in feed_matches(content, platform, posts)
        if not _is_one_of(pid, mine) and not _is_one_of(media.get(pid, ""), mine)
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
    conn: sqlite3.Connection,
    content: Content,
    platform: str,
    stories: Iterable[Mapping[str, Any]],
    since: Optional[datetime] = None,
) -> Optional[Found]:
    """The live story that is this content's: the recorded story id; a story whose
    media is the feed post; else one this pipeline did not post, made right when
    the feed post went live (Meta's auto-share). ``since`` (a request whose answer
    was lost, made then): any story made from :data:`LOST_LOOKBACK` before it that
    is no other content's is taken to be that request's."""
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
            since is not None
            and isinstance(created, datetime)
            and created >= since - LOST_LOOKBACK
            and not _claimed_elsewhere(conn, sid, surface, content.key)
        ):
            return Found(surface, sid, f"live {platform} story made since the lost request")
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
    """Nothing was published: the failure came before the publish call. The
    reservation is released, refused for good, or kept to be asked again later.

    ``again_now=False``: not asked again in the same pass (a byte upload whose
    answer was lost or refused); the next pass reads the surface before it asks.
    ``rate_limited``: Meta refused the call for volume; asked again after a backoff
    (``retry_after``, Meta's own wait, when longer), not in this pass, and the
    platform is left alone for the rest of the pass. ``keep_container``: the
    Instagram container is still good (only its status or quota read failed); it
    is read again after the backoff, never replaced by a new one. ``throttled``: the
    platform that refused, when not the story's own."""

    def __init__(
        self,
        message: str,
        *,
        permanent: bool = False,
        again_now: bool = True,
        rate_limited: bool = False,
        retry_after: Optional[timedelta] = None,
        keep_container: bool = False,
        throttled: Optional[str] = None,
    ):
        super().__init__(message)
        self.permanent = permanent
        self.again_now = again_now and not rate_limited
        self.rate_limited = rate_limited
        self.retry_after = retry_after
        self.keep_container = keep_container
        #: The platform that refused for volume, when it is not the story's own (a
        #: copied photo story's Facebook read): left alone for the rest of the pass.
        self.throttled = throttled


class StoryPublishUnknownError(Exception):
    """The publish call itself (``photo_stories``, a video story's ``finish``,
    ``media_publish``) failed or answered with no id: the story may be live.
    Recorded ``unconfirmed``; only a read of the account decides whether it is
    posted again."""


def story_not_sent(what: str, exc: BaseException, **kw: Any) -> StoryNotSentError:
    """A pre-publish failure as :class:`StoryNotSentError`, rate limit and Meta's
    wait (``retry_after_s`` on the client's error) carried over. A story client
    raises it ``from exc``."""
    if isinstance(exc, StoryNotSentError):
        kw.setdefault("rate_limited", exc.rate_limited)
        kw.setdefault("keep_container", exc.keep_container)
        kw.setdefault("permanent", exc.permanent)
        kw.setdefault("retry_after", exc.retry_after)
        kw.setdefault("throttled", exc.throttled)
    else:
        wait = getattr(exc, "retry_after_s", None)
        kw.setdefault("rate_limited", is_throttled(exc))
        kw.setdefault(
            "retry_after",
            timedelta(seconds=wait) if type(wait) in (int, float) and wait > 0 else None,
        )
    return StoryNotSentError(f"{what}: {exc}" if what else str(exc), **kw)


def publish_call(request: Callable[[], Any], what: str) -> Any:
    """Make the one publish call of a story. A refused token is raised as it is
    (nothing is made); any other failure is :class:`StoryPublishUnknownError`,
    since the call may have published. Every story client publishes through this,
    and only the publish call goes through it."""
    try:
        return request()
    except Exception as exc:  # noqa: BLE001 -- the call may have published: unconfirmed
        if is_auth_blocked(exc):
            raise
        raise StoryPublishUnknownError(f"{what}: {type(exc).__name__}: {exc}") from exc


class StoryContainerPublishedError(Exception):
    """An Instagram story container's status is ``PUBLISHED``: its story is live and
    nothing is published. The status read names the container, which may not be the
    story's own media id, so the story is found on the account
    (:func:`_container_published`)."""

    def __init__(self, container_id: str):
        super().__init__(f"story container {container_id} already published")
        self.container_id = container_id


class StoryPendingError(Exception):
    """An Instagram story container is still processing; a later pass resumes it."""

    def __init__(self, container_id: str):
        super().__init__(f"story container {container_id} still processing")
        self.container_id = container_id


#: Facebook's CDN, where Graph serves a Page photo's stored copies (``images``):
#: Meta's Reels Publishing API names "fbcdn URLs" as its CDN. Only an https
#: address on ``fbcdn.net`` or a subdomain is accepted as a copied story's photo.
FB_CDN_DOMAIN = "fbcdn.net"
MAX_IMAGE_URL = 2048


def facebook_cdn_image(images: Any) -> str:
    """The largest of a Facebook photo's stored copies (Graph Photo ``images``, a
    list of ``{height, width, source}``), when its address is an https URL on
    Facebook's CDN. Anything else is refused for good (:class:`StoryNotSentError`)."""
    sized = [
        i for i in (images if isinstance(images, list) else [])
        if isinstance(i, dict) and type(i.get("width")) is int and type(i.get("height")) is int
        and isinstance(i.get("source"), str)
    ]  # fmt: skip
    if not sized:
        raise StoryNotSentError("Facebook photo has no stored copy to show", permanent=True)
    url = max(sized, key=lambda i: (i["width"] * i["height"], i["width"]))["source"]
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or ""), parts.port
    except ValueError:
        host, port, parts = "", None, None
    if (
        parts is None
        or len(url) > MAX_IMAGE_URL
        or parts.scheme != "https"
        or port is not None
        or "@" in parts.netloc
        or any(ord(c) < 33 or ord(c) == 127 for c in url)
        or not (host == FB_CDN_DOMAIN or host.endswith("." + FB_CDN_DOMAIN))
    ):
        raise StoryNotSentError(
            f"Facebook photo's copy is not on Facebook's CDN ({host or 'no host'})", permanent=True
        )
    return url


class CopiedPhotoStory:
    """A photo's story on a platform it has no feed post on (``Content.story_from``):
    a Picker photo's Instagram story. Its photo is the public copy of the confirmed
    Facebook photo (``source_photo_id``), read from Graph right before the story
    container is made (:func:`facebook_cdn_image`; Instagram fetches the address,
    nothing is uploaded). A failure is never asked again in the same pass; Facebook
    refusing the read for volume is backed off like any rate limit, and Facebook is
    left alone for the rest of the pass."""

    def __init__(self, story_client: Any, source_client: Any):
        self._story, self._source = story_client, source_client

    def read_stories(self) -> List[Dict[str, Any]]:
        return self._story.read_stories()

    def read_feed(self, kind: str) -> List[Dict[str, Any]]:
        return self._story.read_feed(kind)

    def start_story(self, content: "Content") -> str:
        if not (content.source_photo_id and str(content.source_photo_id).isdigit()):
            raise StoryNotSentError(
                "copied photo story has no Facebook photo to show", permanent=True
            )
        if not _asset(content):
            raise StoryNotSentError("copied photo story needs the approved photo's sha256",
                                    permanent=True)  # fmt: skip
        reader = getattr(self._source, "photo_image_url", None)
        if not callable(reader):
            raise StoryNotSentError(
                "the Facebook story client cannot read the photo's public copy", permanent=True
            )
        source = content.story_from
        try:
            url = reader(str(content.source_photo_id))
        except StoryNotSentError as exc:
            if exc.permanent:
                raise
            if exc.rate_limited:  # Facebook refused the read for volume: backed off
                raise story_not_sent("", exc, throttled=source) from exc
            if not exc.again_now:
                raise
            raise story_not_sent("", exc, again_now=False) from exc
        except Exception as exc:  # noqa: BLE001 -- nothing was asked of Instagram
            # A refused Facebook token must not pause Instagram: not sent, said once.
            # A rate limit is backed off (Meta's own wait when it gave one).
            seen = story_not_sent("", exc)
            raise StoryNotSentError(
                f"Facebook photo's copy not read: {type(exc).__name__}",
                again_now=False,
                rate_limited=seen.rate_limited,
                retry_after=seen.retry_after,
                throttled=source if seen.rate_limited else None,
            ) from exc
        try:
            return self._story.start_story(replace(content, image_url=url))
        except StoryNotSentError as exc:
            if exc.permanent or not exc.again_now:
                raise
            raise story_not_sent("", exc, again_now=False) from exc

    def finish_story(self, container_id: str) -> str:
        return self._story.finish_story(container_id)


@dataclass
class StoryResult:
    posted: int = 0
    already_live: int = 0
    waiting: int = 0
    held: List[str] = field(default_factory=list)
    alerts: List[str] = field(default_factory=list)
    #: Platforms that refused a call for volume this pass: left alone until the next.
    throttled: set = field(default_factory=set)
    #: Every feed post id the pass's contents recorded, per platform: the pipeline's own.
    ours: Dict[str, set] = field(default_factory=dict)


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


def note_plan_unreadable(conn, key, line, alert, now) -> bool:
    """A published post whose publish plan cannot be read, so no story can be made: ``alert``
    gets ``line`` the first time only (the same ledger row ``_alert_once`` keeps), never again
    on later hourly passes. True when this call raised it."""
    init_ledger(conn)
    with conn:
        new = conn.execute(
            "INSERT OR IGNORE INTO meta_surface_alerts VALUES (?,?,?,?)",
            (key, "story", "plan_unreadable", _iso(now)),
        ).rowcount
    if new:
        alert(
            f"{FAILED_PREFIX}: {line}; its publish plan cannot be read, so no story until it is back"
        )
    return bool(new)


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
    contents = list(contents)
    for each in contents:
        for name, post in each.feed.items():
            result.ours.setdefault(name, set()).add(post.post_id)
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
            if platform in result.throttled:  # refused for volume earlier this pass
                result.waiting += 1
                continue
            step = _verify_auto if mode == AUTO else _one
            client = clients[platform]
            if content.story_from:  # a story with no feed post of its own on this platform
                source = clients.get(content.story_from)
                if source is None:
                    result.held.append(
                        f"{content.key} {surface}: no {content.story_from} client to read the "
                        "photo's public copy; story not posted this pass"
                    )
                    continue
                client = CopiedPhotoStory(client, source)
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
                step(conn, content, platform, client, alert, now, result)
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
                if is_throttled(exc):  # a read refused for volume: nothing sent, no count
                    result.throttled.add(platform)
                    result.held.append(
                        f"{content.key} {surface}: {platform} refused a read for volume ({exc}); "
                        f"no {platform} story request this pass"
                    )
                    continue
                _held_error(conn, content.key, surface, exc, alert, result, now)
    story_gaps(conn, contents, [p for p in clients if p not in refused], alert, now, result)
    return result


#: Marks that mean the story is on the surface: read back, Meta's own, or found there.
def _confirmed(mark: Optional[Mapping[str, Any]]) -> bool:
    if not mark:
        return False
    if mark["state"] == LIVE:
        return mark.get("source") not in UNSEEN
    return mark["state"] in (ALREADY_LIVE, AUTO_VERIFIED)


def story_gaps(
    conn: sqlite3.Connection,
    contents: Iterable[Content],
    platforms: Iterable[str],
    alert: Callable[[str], None],
    now: Callable[[], datetime],
    result: StoryResult,
) -> None:
    """The post-check (owner, 2026-12-06: every post and reel reaches both stories):
    a live feed post with no confirmed story on a platform past
    :data:`STORY_CONFIRM_GRACE` is said once per content and surface, unless that
    story already has an alert of its own or is still being worked on a path that
    says it when it gives up (a container processing or retried, a rate-limited
    retry, a lost answer or reservation being settled, a posted story not yet read
    back).
    Within :data:`STORY_LIFETIME` only; it reads only the ledger."""
    platforms = set(platforms)
    for content in contents:
        for platform, feed in content.feed.items():
            if platform not in platforms or platform not in STORY:
                continue
            age = now() - feed.live_at
            if not STORY_CONFIRM_GRACE < age <= STORY_LIFETIME:
                continue
            surface = STORY[platform]
            mark = recorded(conn, content.key, surface)
            if _confirmed(mark) or _working(mark, now) or _alerted(conn, content.key, surface):
                continue
            state = mark["state"] if mark else "no story attempt recorded"
            _alert_once(
                conn, content.key, surface, "story_gap",
                f"{content.key} {surface}: its {platform} feed post went live "
                f"{int(age.total_seconds() // 60)} min ago and no story of it is confirmed "
                f"({state}); asked again inside the {STORY_POST_WINDOW} window",
                alert, result, now(), prefix=FAILED_PREFIX,
            )  # fmt: skip


def _working(mark: Optional[Mapping[str, Any]], now) -> bool:
    """A story still on its way, on a path that alerts by itself if it fails (or a
    reservation, which a later pass settles as a lost answer)."""
    if not mark:
        return False
    if mark["state"] in (CONTAINER, THROTTLED, UNCONFIRMED, RESERVED):
        return True  # each says it when it gives up: retry budget, lost answer, window
    return mark["state"] == LIVE and mark.get("source") in UNSEEN


def _alerted(conn, key, surface) -> bool:
    """Whether this content's story on ``surface`` was already said (any alert but
    the first-failure marker)."""
    return (
        conn.execute(
            "SELECT 1 FROM meta_surface_alerts WHERE content_key=? AND surface=? AND kind<>?",
            (key, surface, ERROR_SEEN),
        ).fetchone()
        is not None
    )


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
    copies = crossposted_copies(content, platform, posts, result.ours.get(platform, ()))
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
    late = now() - feed.live_at > STORY_POST_WINDOW
    if mark and (
        mark["state"] in (CONTAINER, THROTTLED, UNCONFIRMED, RESERVED)
        or (mark["state"] == LIVE and mark.get("source") in UNSEEN)
        or (mark["state"] == MISSED and not late)
    ):  # the pipeline's own fallback story: being finished, retried, settled or read back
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
    mark = recorded(conn, content.key, surface)
    late = now() - feed.live_at > STORY_POST_WINDOW
    if mark and mark["state"] == CONTAINER:
        if late:
            return _missed(conn, content, surface, alert, now, result)
        return _resume(conn, content, surface, client, mark, now, result, alert)
    if mark and mark["state"] == LIVE and mark.get("source") == NOT_SEEN:
        return _verify_posted(conn, content, surface, client, mark, alert, now, result)
    if mark and mark["state"] == LIVE and mark.get("source") == CONTAINER_UNSEEN:
        return _container_published(conn, content, surface, client, mark, alert, now, result)
    if mark and mark["state"] in (UNCONFIRMED, RESERVED):
        if not _settle_lost(conn, content, platform, client, mark, alert, now, result):
            return
        mark = recorded(conn, content.key, surface)
        if mark and mark["state"] == CONTAINER:  # the attempt's own container decides
            return _resume(conn, content, surface, client, mark, now, result, alert)
    if mark and mark["state"] == MISSED and not late:
        # Missed is written only past the window: inside it, the mark is the old 12 h
        # window's, made with no request. The story is asked again (the surface is
        # read first, as always).
        with conn:
            conn.execute(
                "DELETE FROM meta_surface_posts WHERE content_key=? AND surface=? AND state=?",
                (content.key, surface, MISSED),
            )
        mark = None
    if mark and mark["state"] in FINAL:
        return
    if mark and mark["state"] == THROTTLED:
        retry = _when(mark.get("retry_after"))
        if not late and retry and now() < retry:
            result.waiting += 1
            return
    if late:
        if mark and mark["state"] == THROTTLED or not mark and _recent(feed, now):
            return _missed(conn, content, surface, alert, now, result)
        _set(conn, content.key, surface, MISSED, None,
             "feed post live too long ago; story not posted", now=now())  # fmt: skip
        result.held.append(
            f"{content.key} {surface}: feed post went live over {STORY_POST_WINDOW} ago; story not posted"
        )
        return
    # One story per approved photo per platform: another content's claim refuses it.
    asset = _asset(content)
    owner = _asset_owner(conn, asset, surface) if asset else None
    if owner not in (None, content.key):
        return _duplicate(conn, content, surface, owner, alert, now, result)
    # Reserve-time check: the surface itself, then the feed for a crossposted copy.
    if _found_live(conn, content, platform, client, alert, now, result):
        return
    _crosspost_check(conn, content, platform, client.read_feed(content.kind), alert, now, result)
    if not _reserve(conn, content.key, surface, now(), asset):
        owner = _asset_owner(conn, asset, surface) if asset else None
        if owner not in (None, content.key):  # claimed by another content meanwhile
            return _duplicate(conn, content, surface, owner, alert, now, result)
        return  # another pass holds it
    # Claim-time check, a fresh read, right before the one request.
    if _found_live(conn, content, platform, client, alert, now, result):
        return
    _request(conn, content, platform, client, alert, now, result)


def _request(conn, content, platform, client, alert, now, result) -> None:
    """The story request, on a reservation this pass holds. Classed by whether the
    publish call was made: a :class:`StoryNotSentError` (nothing published) is
    asked again, a rate limit after a backoff; anything else may have published
    and is ``unconfirmed``, settled only by reading the account."""
    surface = STORY[platform]
    note = _noter(conn, content.key, surface, now)
    try:
        for ask in (1, 2):  # one immediate retry when a request made nothing
            try:
                if callable(getattr(type(client), "start_story", None)):
                    container = client.start_story(content)
                    note(CONTAINER, container, "container created", tries=0)
                    _mark_started(conn, content.key, surface, now())
                    mark = recorded(conn, content.key, surface)
                    return _resume(conn, content, surface, client, mark, now, result, alert)
                story_id = client.publish_story(content)
                break
            except StoryNotSentError as exc:
                if exc.permanent or not exc.again_now or exc.rate_limited or ask == 2:
                    raise
                result.held.append(f"{content.key} {surface}: not sent ({exc}); asked once more")
    except StoryNotSentError as exc:
        if exc.rate_limited and not exc.permanent:
            return _retry_later(conn, content, platform, exc, alert, now, result)
        _not_sent(conn, content, surface, exc, now, result, alert, tries=2 if exc.again_now else 1)
        return
    except Exception as exc:  # noqa: BLE001 -- the publish call may have published
        if is_auth_blocked(exc):  # refused, so nothing was made: asked again once it works
            _release(conn, content.key, surface)
            raise
        return _lost(conn, content, surface, exc, now, result)
    _posted(conn, content, surface, client, story_id, alert, now, result)


def _lost(conn, content, surface, exc, now, result) -> None:
    """The only place a story is recorded ``unconfirmed``: its publish call was
    made and its answer is not known (:class:`StoryPublishUnknownError`, or an
    error a client did not class). Never posted again until a read of the account
    shows no story from this attempt (:func:`_settle_lost`)."""
    _set(conn, content.key, surface, UNCONFIRMED, None, f"answer lost: {type(exc).__name__}",
         now=now())  # fmt: skip
    result.held.append(
        f"{content.key} {surface}: publish sent, answer lost ({exc}); the account is read "
        f"after {VERIFY_WINDOW} before any re-post"
    )


def _recent(feed: FeedPost, now) -> bool:
    """A feed post still inside the recurring pass's follow-up (:data:`STORY_LIFETIME`)."""
    return now() - feed.live_at <= STORY_LIFETIME


def _missed(conn, content, surface, alert, now, result) -> None:
    """The window closed with the story not confirmed: recorded missed and said once.
    The photo's claim is kept (whatever was made stays the only one)."""
    _set(conn, content.key, surface, MISSED, None,
         "story window closed before the story was confirmed", now=now())  # fmt: skip
    line = (
        f"{content.key} {surface}: the {STORY_POST_WINDOW} story window closed with no "
        "story confirmed; none is posted now (check the account)"
    )
    result.held.append(line)
    _alert_once(conn, content.key, surface, "story_missed", line, alert, result, now(),
                prefix=FAILED_PREFIX)  # fmt: skip


def _retry_later(conn, content, platform, exc, alert, now, result, *, container=False) -> None:
    """Nothing was published and the cause passes (a rate limit; a container whose
    read failed): kept, asked again after a backoff (:data:`RETRY_FIRST` doubling
    to :data:`RETRY_LONGEST`, or Meta's own wait when longer), within the window.
    The photo's claim stays. A rate limit leaves the platform alone for the rest of
    the pass. :data:`RETRY_BUDGET` spent is said once; asking goes on."""
    surface = STORY[platform]
    with conn:
        conn.execute(
            "UPDATE meta_surface_posts SET retries=retries+1 WHERE content_key=? AND surface=?",
            (content.key, surface),
        )
        row = conn.execute(
            "SELECT retries FROM meta_surface_posts WHERE content_key=? AND surface=?",
            (content.key, surface),
        ).fetchone()
    tries = int(row[0]) if row else 1
    wait = min(RETRY_FIRST * 2 ** min(tries - 1, 16), RETRY_LONGEST)
    if exc.retry_after is not None and exc.retry_after > wait:
        wait = exc.retry_after
    later = now() + wait
    state, why = (CONTAINER, "container kept") if container else (THROTTLED, "not sent")
    _set(conn, content.key, surface, state, None, f"{why}: {exc}"[:300], now=now(),
         retry_after=_iso(later))  # fmt: skip
    if exc.rate_limited:
        result.throttled.add(exc.throttled or platform)
    result.waiting += 1
    result.held.append(
        f"{content.key} {surface}: not sent ({exc}); asked again after {_iso(later)} (try {tries})"
    )
    if tries >= RETRY_BUDGET and alert is not None:
        closes = content.feed[platform].live_at + STORY_POST_WINDOW
        _alert_once(
            conn, content.key, surface, "story_retrying",
            f"{content.key} {surface}: not posted after {tries} tries ({exc}); no other "
            f"route posts a story, so it is asked again at most every {RETRY_LONGEST} "
            f"until the story window closes at {_iso(closes)}",
            alert, result, now(), prefix=FAILED_PREFIX,
        )  # fmt: skip


def _settle_lost(conn, content, platform, client, mark, alert, now, result) -> bool:
    """A story whose request may have gone out with no answer (``unconfirmed``, or a
    reservation whose pass died). True when the account provably shows no story
    from that attempt and it may be asked again (the mark is released, or turned
    back to its Instagram container, whose own status then decides); False when
    it is settled or still waiting. Never posts. A failed read raises."""
    surface = STORY[platform]
    attempt = _when(mark.get("noted_at")) or now()
    age = now() - attempt
    fresh = mark["state"] == RESERVED and age < VERIFY_WINDOW
    stories = client.read_stories()
    found = story_match(conn, content, platform, stories, since=attempt)
    if found:
        _set(conn, content.key, surface, LIVE, found.post_id,
             f"{VERIFIED} (read back after a lost answer)", now=now())  # fmt: skip
        result.already_live += 1
        # A lost answer is where a second story could come from: counted, said once.
        _exactly_one(conn, content, surface, found.post_id, stories, alert, now, result,
                     since=attempt)  # fmt: skip
        return False
    if fresh:  # a reservation a running pass may still be using
        result.waiting += 1
        return False
    line = (
        f"{content.key} {surface}: a story request's answer was lost and no story reads "
        f"back; the account is read again and the story posted again only if none shows"
    )
    if age < VERIFY_WINDOW:  # a story can take a moment to show: not judged yet
        result.held.append(line)
        _alert_once(conn, content.key, surface, "story_lost", line, alert, result, now(),
                    prefix=FAILED_PREFIX)  # fmt: skip
        return False
    if now() - content.feed[platform].live_at > STORY_POST_WINDOW:
        _missed(conn, content, surface, alert, now, result)
        return False
    _alert_once(conn, content.key, surface, "story_lost", line, alert, result, now(),
                prefix=FAILED_PREFIX)  # fmt: skip
    container = str(mark.get("post_id") or "")
    if container and callable(getattr(type(client), "finish_story", None)):
        # Instagram: the attempt's container says whether it published (PUBLISHED, and
        # finish_story returns that story) or did not (FINISHED: published now, once,
        # through the same container; the read above showed no story since the attempt).
        _set(conn, content.key, surface, CONTAINER, None,
             "answer lost; the container's status decides", now=now(), tries=0)  # fmt: skip
        return True
    result.held.append(
        f"{content.key} {surface}: no story from the lost attempt reads back after "
        f"{VERIFY_WINDOW}; posted again"
    )
    with conn:  # the photo's claim stays this content's
        conn.execute(
            "DELETE FROM meta_surface_posts WHERE content_key=? AND surface=?",
            (content.key, surface),
        )
    return True


def _mark_started(conn, key, surface, moment: datetime) -> None:
    """When this content's Instagram container was made: the earliest its story can be."""
    with conn:
        conn.execute(
            "UPDATE meta_surface_posts SET started_at=? WHERE content_key=? AND surface=?",
            (_iso(moment), key, surface),
        )


def _started(conn, key, surface) -> Optional[datetime]:
    row = conn.execute(
        "SELECT started_at FROM meta_surface_posts WHERE content_key=? AND surface=?",
        (key, surface),
    ).fetchone()
    return _when(row[0]) if row and row[0] else None


def _container_published(conn, content, surface, client, mark, alert, now, result) -> None:
    """Instagram says this content's story container is ``PUBLISHED``: its story is
    live (a ``media_publish`` answer lost, or a pass that died after it) and nothing
    is published. The status read names the container, which may not be the story's
    media id (``check_container_status``'s open question), so the story is found on
    the account (:func:`story_match`): the container's id itself, else a story made
    since the container (its ``started_at``; the feed post going live for a ledger
    made before that was kept) that is no other content's. Found: recorded
    verified, and exactly one counted (:func:`_exactly_one`). Not read back: kept
    with the container's id, looked for on later passes, and said once when still
    unseen after :data:`VERIFY_WINDOW`."""
    platform = next(p for p, s in STORY.items() if s == surface)
    container = str(mark.get("post_id") or "")
    since = _started(conn, content.key, surface) or content.feed[platform].live_at - CLOCK_SKEW
    try:
        stories = client.read_stories()
    except Exception as exc:  # noqa: BLE001 -- unread: looked for again on a later pass
        if is_auth_blocked(exc):
            raise
        stories = []
    found = story_match(conn, content, platform, stories, since=since)
    if found:
        _set(conn, content.key, surface, LIVE, found.post_id,
             f"{VERIFIED} (Instagram container {container} published)", now=now())  # fmt: skip
        result.already_live += 1
        _exactly_one(conn, content, surface, found.post_id, stories, alert, now, result,
                     since=since)  # fmt: skip
        return
    if not (mark["state"] == LIVE and mark.get("source") == CONTAINER_UNSEEN):
        _set(conn, content.key, surface, LIVE, container, CONTAINER_UNSEEN, now=now())
        result.waiting += 1
        return
    if now() - (_when(mark.get("noted_at")) or now()) < VERIFY_WINDOW:
        result.waiting += 1
        return
    _alert_once(
        conn, content.key, surface, "story_unseen",
        f"{content.key} {surface}: Instagram says story container {container} was published "
        f"over {VERIFY_WINDOW} ago, and no story made since it reads back on the account",
        alert, result, now(), prefix=FAILED_PREFIX,
    )  # fmt: skip


def _duplicate(conn, content, surface, owner, alert, now, result) -> None:
    """The same approved photo's story on ``surface`` is ``owner``'s (pending,
    unknown or live): this content's is never posted; said once."""
    _set(conn, content.key, surface, DUPLICATE, None,
         f"same approved photo as {owner}, whose {surface} it is; not posted", now=now())  # fmt: skip
    result.held.append(f"{content.key} {surface}: same approved photo as {owner}; not posted")
    _alert_once(
        conn, content.key, surface, "duplicate",
        f"{content.key} {surface}: the same approved photo already has its {surface} "
        f"({owner}); no second story posted",
        alert, result, now(), prefix="META STORY CHECK",
    )  # fmt: skip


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
        stories = client.read_stories()
        seen = story_id in [str(s.get("id") or "") for s in stories]
    except Exception as exc:  # noqa: BLE001 -- unread: checked again on a later pass
        if is_auth_blocked(exc):
            raise
        stories, seen = [], False
    if seen:
        _set(conn, content.key, surface, LIVE, story_id, VERIFIED, now=now())
        if _asset(content):
            _exactly_one(conn, content, surface, story_id, stories, alert, now, result)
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


def _exactly_one(conn, content, surface, story_id, stories, alert, now, result, since=None) -> None:
    """Read back after posting: exactly one story of this content must be on the
    surface (ours; any other is Meta's or a second post). ``since`` (a request whose
    answer was lost, or an Instagram container, made then): any story made from
    :data:`LOST_LOOKBACK` before it that is no other content's counts too, as in
    :func:`story_match`. More is said once; nothing is deleted."""
    platform = next(p for p, s in STORY.items() if s == surface)
    feed = content.feed.get(platform)
    ids = []
    for story in stories:
        sid = str(story.get("id") or "")
        created = story.get("created")
        if not sid or (sid != story_id and _claimed_elsewhere(conn, sid, surface, content.key)):
            continue
        media = str(story.get("media_id") or "")
        if (
            sid == story_id
            or (feed and media and media in (feed.post_id, feed.post_id.split("_")[-1]))
            or (
                feed
                and isinstance(created, datetime)
                and feed.live_at - CLOCK_SKEW <= created <= feed.live_at + AUTO_SHARE_WINDOW
            )
            or (
                since is not None
                and isinstance(created, datetime)
                and created >= since - LOST_LOOKBACK
            )  # fmt: skip
        ):
            ids.append(sid)
    if len(ids) != 1:
        one = "one approved photo" if _asset(content) else "one post"
        _alert_once(
            conn, content.key, surface, "story_count",
            f"{content.key} {surface}: {len(ids)} stories of {one} read back "
            f"({', '.join(ids[:3])}); exactly one expected, nothing deleted",
            alert, result, now(), prefix="META STORY CHECK",
        )  # fmt: skip


def _not_sent(conn, content, surface, exc, now, result, alert=None, tries=1) -> None:
    """Nothing was made. Refused for good (a photo with neither a public address
    nor its approved file, a Facebook video story outside 3 to 60 s) or failed (``tries`` asks this pass):
    one alert, named with its cause. A failure that may pass is released, so the
    next story pass (``dispatch-queue``, photo posts and reels alike) asks again."""
    note = _noter(conn, content.key, surface, now)
    if exc.permanent:
        note(REFUSED, source=str(exc)[:300])
        _free_asset(conn, content.key, surface)  # nothing was made: the photo is not taken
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
        conn.execute(
            "DELETE FROM meta_story_assets WHERE surface=? AND content_key=?", (surface, key)
        )


def _resume(conn, content, surface, client, mark, now, result, alert=None) -> None:
    note = _noter(conn, content.key, surface, now)
    retry = _when(mark.get("retry_after"))
    if retry and now() < retry:
        result.waiting += 1
        return
    try:
        story_id = client.finish_story(mark["post_id"])
    except StoryContainerPublishedError:
        return _container_published(conn, content, surface, client, mark, alert, now, result)
    except StoryPendingError:
        tries = int(mark.get("tries") or 0) + 1
        if tries >= CONTAINER_TRIES:
            note(REFUSED, None, "container never finished processing")
            _free_asset(conn, content.key, surface)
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
        if not exc.permanent and (exc.keep_container or exc.rate_limited):
            # Before media_publish (its status or quota read): the container is kept.
            platform = next(p for p, s in STORY.items() if s == surface)
            return _retry_later(conn, content, platform, exc, alert, now, result,
                                container=exc.keep_container)  # fmt: skip
        _not_sent(conn, content, surface, exc, now, result, alert)
        return
    except Exception as exc:  # noqa: BLE001 -- media_publish may have published
        if is_auth_blocked(exc):  # the container stays, resumed once the token works
            raise
        return _lost(conn, content, surface, exc, now, result)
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
    instagram_client: Optional[Any] = None,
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
    story back, asks again after a failure, and alerts, as it does for a reel.

    ``instagram_client`` (a Facebook photo post only): the post's Instagram story
    too, for a photo posted to the Facebook feed alone (a media-bridge Picker
    photo; owner, 2026-12-05: every post reaches both stories). It is authorized
    by the confirmed Facebook post, needs no Instagram feed post, and shows the
    Facebook photo's public copy (:class:`CopiedPhotoStory`); it is keyed on the
    approved photo's sha256 like the Facebook story, so each platform gets exactly
    one story of that photo."""
    if instagram_client is not None and platform != FACEBOOK:
        raise ValueError("an Instagram story copied from a feed post follows a Facebook post")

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

    def copied(row, request, feed):
        shas = [s for s in (request.get("media_sha256s") or ()) if isinstance(s, str)]
        sha = request.get("media_sha256") or (shas[0] if shas else None)
        caption = str(request.get("caption") or "")
        return Content(
            key=content_key(row),
            kind="photo",
            feed={INSTAGRAM: feed[FACEBOOK]},
            match_texts=(caption,) if caption else (),
            image_sha256=str(sha) if sha else None,
            story_from=FACEBOOK,
            source_photo_id=_facebook_photo_id(conn, row),
        )

    copy = (INSTAGRAM, instagram_client, copied) if instagram_client is not None else None
    return _feed_story_step(
        conn, platform, "photo post", photo, enroll_photo,
        client=client, alert=alert, surfaces=surfaces, now=now, pause=pause, copy=copy,
    )  # fmt: skip


def _facebook_photo_id(conn: sqlite3.Connection, row: Mapping[str, Any]) -> Optional[str]:
    """The Graph photo id of a confirmed Facebook photo post's first photo: the
    single photo's own id, or a photo set's first child."""
    kind, found = row.get("upload_kind"), None
    if kind == "facebook_page_photo":
        found = row.get("platform_upload_id")
    elif kind == "facebook_page_photo_set":
        try:
            child = conn.execute(
                "SELECT photo_id FROM facebook_photo_set_children WHERE delivery_id=? "
                "AND item_index=0",
                (row.get("id"),),
            ).fetchone()
        except sqlite3.Error:
            child = None
        found = child[0] if child else None
    return str(found) if found and str(found).isdigit() else None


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


def _feed_story_step(
    conn, platform, what, build, enroll, *, client, alert, surfaces, now, pause, copy=None
):
    """A delivery's ``story=`` step: ``build(row, request, feed)`` names the content,
    ``enroll`` records it for the recurring pass, then :func:`post_stories` runs.
    ``copy`` (``(platform, client, build)``): a story on another platform with no
    feed post of its own there, recorded and posted after this platform's."""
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
        contents, clients = [content], {platform: client}
        if copy is not None:
            other, other_client, build_copy = copy
            copied = _enroll_copy(
                conn,
                lambda: build_copy(row, request, {platform: FeedPost(post_id, live)}),
                other,
                clock(),
                lambda exc: alert(
                    f"{FAILED_PREFIX}: {content.key} {STORY[other]}: the {what} was not "
                    f"recorded for its {other} story ({type(exc).__name__}: {exc}); "
                    "no story posted"
                ),
            )
            if copied is not None:
                contents.append(copied)
                clients[other] = other_client
        return post_stories(
            conn,
            contents,
            surfaces=chosen,
            clients=clients,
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


def _enroll_copy(
    conn: sqlite3.Connection,
    build: Callable[[], Content],
    platform: str,
    now: datetime,
    failed: Callable[[Exception], Any],
) -> Optional[Content]:
    """Name and record a copy story in the local ledger; ``None`` (after
    ``failed``) when that fails, so the feed platform's own story still goes."""
    try:
        copied = build()
        enroll_photo_copy(conn, copied, platform, now)
    except Exception as exc:  # noqa: BLE001 -- this platform's story still goes
        failed(exc)
        return None
    return copied


def enroll_photo_copy(
    conn: sqlite3.Connection, content: Content, platform: str, now: datetime
) -> None:
    """Record a photo post's story on ``platform``, where it has no feed post
    (``content.story_from``): as :func:`enroll_photo`, plus where its photo comes
    from (``meta_story_copies``). A row this platform's own feed post recorded is
    left alone: that post's story is the one."""
    init_ledger(conn)
    own = conn.execute(
        "SELECT 1 FROM meta_story_photos p WHERE p.content_key=? AND p.platform=? AND NOT "
        "EXISTS (SELECT 1 FROM meta_story_copies c WHERE c.content_key=p.content_key "
        "AND c.platform=p.platform)",
        (content.key, platform),
    ).fetchone()
    if own is not None or not content.story_from:
        return
    enroll_photo(conn, content, platform, now)
    with conn:
        conn.execute(
            "INSERT INTO meta_story_copies (content_key, platform, story_from, source_photo_id, "
            "noted_at) VALUES (?,?,?,?,?) ON CONFLICT(content_key, platform) DO UPDATE SET "
            "story_from=excluded.story_from, "
            "source_photo_id=COALESCE(excluded.source_photo_id, source_photo_id), "
            "noted_at=excluded.noted_at",
            (content.key, platform, content.story_from, content.source_photo_id, _iso(now)),
        )  # fmt: skip


def photo_contents(conn: sqlite3.Connection, now: datetime) -> List[Content]:
    """The recorded photo posts (:func:`enroll_photo`) whose feed post went live
    within :data:`STORY_LIFETIME`, one :class:`Content` per post and platform, for
    the recurring story pass. A story already settled costs no request there: the
    ledger mark answers first."""
    init_ledger(conn)
    rows = conn.execute(
        "SELECT p.content_key, p.platform, p.post_id, p.live_at, p.image_url, p.caption, "
        "p.image_path, p.image_sha256, c.story_from, c.source_photo_id "
        "FROM meta_story_photos p LEFT JOIN meta_story_copies c "
        "ON c.content_key=p.content_key AND c.platform=p.platform ORDER BY p.live_at"
    ).fetchall()
    contents = []
    for key, platform, post_id, live_at, image_url, caption, path, sha256, came, photo in (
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
                story_from=came or None,
                source_photo_id=photo or None,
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
    ``apply`` nothing is posted or recorded. A past refused, missed or throttled mark
    does not stop it, since the read is the check. A lost answer (``unconfirmed``)
    is settled as the story pass settles it: any story made since that request is
    taken to be it, and nothing is posted before :data:`VERIFY_WINDOW` has passed.
    Inside :data:`STORY_POST_WINDOW` only. Returns one line saying what happened."""
    init_ledger(conn)
    surface, line = STORY[platform], f"{content.key} {STORY[platform]}"
    mark = recorded(conn, content.key, surface)
    if mark and mark["state"] in (LIVE, ALREADY_LIVE, AUTO_VERIFIED, CONTAINER):
        return f"{line}: already {mark['state']} ({mark.get('post_id') or '-'}); nothing posted"
    if mark and mark["state"] == RESERVED and now() - _when(mark["noted_at"]) < VERIFY_WINDOW:
        return f"{line}: a story pass holds it right now; nothing posted"
    lost = _when(mark["noted_at"]) if mark and mark["state"] in (UNCONFIRMED, RESERVED) else None
    found = story_match(conn, content, platform, client.read_stories(), since=lost)
    if found:
        if apply:
            _set(conn, content.key, surface, ALREADY_LIVE, found.post_id, found.source, now=now())
        return f"{line}: already live ({found.post_id}); nothing posted"
    if lost is not None and now() - lost < VERIFY_WINDOW:
        return (
            f"{line}: a story request's answer was lost at {_iso(lost)}; the account is read "
            f"again {VERIFY_WINDOW} after it, before any re-post; nothing posted"
        )
    if not apply:
        return f"{line}: no story there; would post it (dry run, --apply posts it)"
    if lost is None:  # a lost answer keeps its mark: _one settles it from the account
        _release(conn, content.key, surface)
    result = StoryResult()
    _one(conn, content, platform, client, alert, now, result)
    mark = recorded(conn, content.key, surface) or {}
    tail = "; ".join(result.held + result.alerts)
    state = f"{mark.get('state') or 'not posted'} ({mark.get('post_id') or '-'})"
    return f"{line}: {state}" + (f"; {tail}" if tail else "")
