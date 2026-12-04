"""Whether a day reel is already live on a platform: the account's own latest posts.

``build_live_lookup(credentials_dir)`` is ``drain_queue(reel_live_lookup=...)``'s
check, beside the recorded marks in ``day_reel_gate``; ``credentials_dir`` is a
callable, read only when a Meta read is due. It lives in ``publishing/`` because it
holds the platform clients (tests/test_platform_client_boundary.py).
"""

from __future__ import annotations

from datetime import timezone
from pathlib import Path
from typing import Callable, Dict


class LiveReadRefusedError(Exception):
    """YouTube refused its token while reading the channel's uploads. It carries
    ``queue_state = "auth_blocked"`` like the Meta adapters' refusals, so the drain
    pauses YouTube (``queue.is_auth_blocked``) instead of only holding the reel."""

    queue_state = "auth_blocked"


def build_live_lookup(credentials_dir: Callable[[], Path]):
    """``lookup(platform, row, record)`` for ``drain_queue(reel_live_lookup=...)``: the
    live post's link when the day reel is already on that platform, else None.

    Reads the account's latest posts (Instagram media, the Facebook Page's reels and
    videos, the YouTube channel's uploads) once per platform per pass, only when a due
    day reel asks, and matches the reel's own words since it was queued
    (``day_reel_gate.matches``/``recent_since``). Any failure raises, which holds the reel."""
    from . import day_reel_gate
    from .ig_media_scan import parse_ts

    cache: Dict[str, list] = {}

    def _posts(platform: str) -> list:
        if platform in cache:
            return cache[platform]
        if platform == "youtube":
            from ..pipeline.drive_phases.youtube_uploader import (
                YouTubeUploader,
                youtube_auth_refused,
            )
            from .youtube_uploads_listing import list_uploads

            try:
                uploads = list_uploads(
                    YouTubeUploader()._build_service(), limit=day_reel_gate.SCAN_LIMIT
                )
            except Exception as exc:
                if youtube_auth_refused(exc):
                    raise LiveReadRefusedError(f"YouTube refused its token: {exc}") from exc
                raise
            posts = [
                {"text": u.title, "at": u.published_at, "url": f"https://youtu.be/{u.video_id}"}
                for u in uploads
            ]
        else:
            from .meta_auth import load_meta_credentials

            meta = load_meta_credentials(Path(credentials_dir()))
            if platform == "instagram":
                from .instagram_adapter import InstagramReelsAdapter

                media = InstagramReelsAdapter(meta).list_recent_media(day_reel_gate.SCAN_LIMIT)
                posts = [
                    {"text": m.get("caption"), "at": m.get("timestamp"), "url": m.get("permalink")}
                    for m in media
                ]
            else:
                from .facebook_adapter import FacebookReelsAdapter, reel_permalink

                videos = FacebookReelsAdapter(meta).list_recent_videos(day_reel_gate.SCAN_LIMIT)
                posts = [
                    {
                        "text": v.get("description"),
                        "at": v.get("created_time"),
                        "url": absolute_or(v.get("permalink_url"), reel_permalink(str(v["id"]))),
                    }
                    for v in videos
                ]
        cache[platform] = posts
        return posts

    def lookup(platform, row, record):
        words = day_reel_gate.caption_for(record, platform)
        since = day_reel_gate.recent_since(row)
        for post in _posts(platform):
            at = parse_ts(post.get("at"))
            if at is not None and at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            if at is not None and at < since:
                continue
            if day_reel_gate.matches(words, post.get("text")) and post.get("url"):
                return str(post["url"])
        return None

    return lookup


def build_photo_post_lookup(credentials_dir: Callable[[], Path]):
    """``lookup(link) -> live time or None``: when the day's photo post went live on the
    Facebook Page, read from Meta, for a photo post the media bridge spool has no row
    for (published from a browser). The post is the Page's own published post whose
    words or own first comment carry the journal day link (``#day-1`` never matches
    ``#day-12``); its ``created_time`` is the time, the earliest when several match.
    Any failure raises (``day_reel_schedule.meta_photo_post_time`` says so; the reel
    waits). ``credentials_dir`` is read only when a read is due."""
    import re
    from datetime import datetime

    from . import day_reel_gate
    from .facebook_adapter import FacebookReelsAdapter
    from .meta_auth import load_meta_credentials

    def lookup(link: str):
        meta = load_meta_credentials(Path(credentials_dir()))
        page = str(meta["page_id"])
        same_day = re.compile(re.escape(link.strip()) + r"(?![0-9])")
        times = []
        for post in FacebookReelsAdapter(meta).list_recent_posts(day_reel_gate.SCAN_LIMIT):
            own = [
                c.get("message")
                for c in ((post.get("comments") or {}).get("data") or [])
                if str((c.get("from") or {}).get("id")) == page
            ]
            if not any(same_day.search(t or "") for t in [post.get("message"), *own]):
                continue
            at = datetime.strptime(str(post["created_time"]), "%Y-%m-%dT%H:%M:%S%z")
            times.append(at.astimezone(timezone.utc))
        return min(times) if times else None

    return lookup


def absolute_or(url, fallback: str) -> str:
    from .facebook_adapter import absolute_permalink

    return absolute_permalink(url) or fallback
