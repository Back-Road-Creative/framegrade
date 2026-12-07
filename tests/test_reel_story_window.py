"""The hourly story pass reads only posts still inside the story window.

Dec 7 2026: every hourly pass printed ``stories: ireland-2025-09-17-mizen-s1#7
skipped (PublishPlanFormatError ...)`` for a reel that went live on Sep 10, three
months after its story window closed: ``_reel_story_contents`` loaded the publish
plan of every published reel ever made, then ``meta_surfaces`` dropped the old ones.
The hourly pass now leaves out a post whose every feed post is past
``meta_surfaces.STORY_LIFETIME`` before any plan is read; ``queue share-story``
(no ``now``) still finds any live post.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from gomoveshift.cli.handlers import dispatch_queue
from gomoveshift.publishing import meta_surfaces
from gomoveshift.publishing.queue import enqueue, open_queue_db

NOW = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)


def _queue(tmp_path, live_at):
    conn = open_queue_db(tmp_path)
    for platform in ("facebook", "instagram"):
        enqueue(conn, "old-reel", 1, platform, "H" + platform, first_comment_text=None)
    conn.execute(
        "UPDATE deliveries SET status='published', platform_post_id='p1', "
        "published_at=?, sidecar_path='plan.json'",
        (live_at.isoformat(),),
    )
    conn.commit()
    return conn


def _loader(read):
    media = SimpleNamespace(path="/nowhere/short_01.mp4", duration_seconds=20.0)
    payloads = SimpleNamespace(facebook=None, instagram=None)

    def load(sidecar):
        read.append(sidecar)
        return SimpleNamespace(shorts=(SimpleNamespace(media=media, payloads=payloads),))

    return load


def test_a_post_past_the_story_lifetime_is_never_read(tmp_path, monkeypatch, capsys):
    conn = _queue(tmp_path, NOW - meta_surfaces.STORY_LIFETIME - timedelta(minutes=1))
    read = []
    assert dispatch_queue._reel_story_contents(conn, _loader(read), now=NOW) == []
    assert read == [] and "skipped" not in capsys.readouterr().out


def test_a_post_inside_the_story_lifetime_is_still_read(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_queue, "ensure_instagram_rendition", lambda path, **_: path)
    monkeypatch.setattr(
        "gomoveshift.publishing.story_variant.story_video", lambda path, seconds: (path, seconds)
    )
    conn = _queue(tmp_path, NOW - meta_surfaces.STORY_LIFETIME + timedelta(minutes=5))
    read = []
    contents = dispatch_queue._reel_story_contents(conn, _loader(read), now=NOW)
    assert read == ["plan.json"] and [c.key for c in contents] == ["old-reel"]


def test_share_story_with_no_now_still_finds_an_old_post(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_queue, "ensure_instagram_rendition", lambda path, **_: path)
    monkeypatch.setattr(
        "gomoveshift.publishing.story_variant.story_video", lambda path, seconds: (path, seconds)
    )
    conn = _queue(tmp_path, NOW - timedelta(days=90))
    read = []
    contents = dispatch_queue._reel_story_contents(conn, _loader(read))
    assert read == ["plan.json"] and [c.key for c in contents] == ["old-reel"]
