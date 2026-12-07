"""A reel's stories are made from its Instagram rendition, never the master.

2026-12-05/06, the coast reel (asset:b244868d): its 2160x3840 60 fps master at
83 Mbps went to Instagram's story upload as-is, and all 23 hourly tries died with
rupload ``ProcessingFailedError`` until the story window closed; its feed reel,
sent the rendition, went live. The story pass now builds from the same
rendition (at most 1080x1920, 30 fps, 24 Mbps) before any request.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from gomoveshift.cli.handlers import dispatch_queue
from gomoveshift.publishing import story_variant
from gomoveshift.publishing.queue import enqueue, open_queue_db


def _queue(tmp_path):
    conn = open_queue_db(tmp_path)
    for platform in ("facebook", "instagram"):
        enqueue(conn, "asset:coast", 1, platform, "H" + platform, first_comment_text=None)
    conn.execute(
        "UPDATE deliveries SET status='published', platform_post_id='p1', "
        "published_at='2026-12-05T20:47:00+00:00', sidecar_path='plan.json'"
    )
    conn.commit()
    return conn


def _plan(master):
    media = SimpleNamespace(path=str(master), duration_seconds=27.3)
    payloads = SimpleNamespace(facebook=None, instagram=None)
    return lambda _: SimpleNamespace(shorts=(SimpleNamespace(media=media, payloads=payloads),))


def test_a_reels_story_is_made_from_its_instagram_rendition(tmp_path, monkeypatch):
    master = tmp_path / "short_01.mp4"
    master.write_bytes(b"\0" * 8)
    rendition = tmp_path / "short_01.instagram-h264.mp4"
    asked = []

    def fake_rendition(source, **_):
        asked.append(Path(source))
        rendition.write_bytes(b"\1" * 8)
        return rendition

    monkeypatch.setattr(dispatch_queue, "ensure_instagram_rendition", fake_rendition)
    monkeypatch.setattr(story_variant, "story_spec_problems", lambda _path: [])
    contents = dispatch_queue._reel_story_contents(_queue(tmp_path), _plan(master))
    assert asked == [master]
    assert [c.video_path for c in contents] == [rendition]


def test_a_reel_whose_rendition_fails_gets_no_story_and_says_why(tmp_path, monkeypatch, capsys):
    master = tmp_path / "short_01.mp4"
    master.write_bytes(b"\0" * 8)

    def broken(source, **_):
        raise RuntimeError("ffmpeg exited 1")

    monkeypatch.setattr(dispatch_queue, "ensure_instagram_rendition", broken)
    assert dispatch_queue._reel_story_contents(_queue(tmp_path), _plan(master)) == []
    assert "story version not made" in capsys.readouterr().out
