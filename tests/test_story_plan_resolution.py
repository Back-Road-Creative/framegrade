"""The story step finds a published reel's publish plan like the rest of the publish path,
and a plan that cannot be found is reported once, not on every pass.

Dec 5-7 2026: every hourly pass printed ``stories: <project>#7 skipped
(PublishPlanFormatError: ... unreadable ...)`` for a row whose recorded sidecar path no
longer existed (the run's output moved to another root). The loader's fallback
(``<sidecar dir>/<project>_publish_plan.json``) was never tried by the story step."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers import dispatch_queue
from gomoveshift.publishing import meta_surfaces
from gomoveshift.publishing.queue import enqueue, open_queue_db

NOW = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)
PROJECT = "some-drive-s1"


@pytest.fixture(autouse=True)
def _no_media(monkeypatch):
    monkeypatch.setattr(dispatch_queue, "ensure_instagram_rendition", lambda path, **_: path)
    monkeypatch.setattr(
        "gomoveshift.publishing.story_variant.story_video", lambda path, seconds: (path, seconds)
    )


def _queue(tmp_path, recorded):
    conn = open_queue_db(tmp_path / "spool")
    for platform in ("facebook", "instagram"):
        enqueue(conn, PROJECT, 7, platform, "H" + platform, first_comment_text=None)
    conn.execute(
        "UPDATE deliveries SET status='published', platform_post_id='p1', "
        "published_at=?, sidecar_path=?",
        ((NOW - timedelta(hours=1)).isoformat(), str(recorded)),
    )
    conn.commit()
    return conn


def _loader(read):
    media = SimpleNamespace(path="/nowhere/s7.mp4", duration_seconds=20.0)
    payloads = SimpleNamespace(facebook=None, instagram=None)

    def load(path):
        read.append(str(path))
        if not path or not Path(path).is_file():
            raise OSError(f"unreadable: {path}")
        return SimpleNamespace(
            shorts=(SimpleNamespace(short_index=7, media=media, payloads=payloads),)
        )

    return load


def _plan_file(directory):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{PROJECT}_publish_plan.json"
    path.write_text("{}", encoding="utf-8")
    return path


def test_a_moved_plan_is_found_under_a_fallback_dir(tmp_path):
    moved = _plan_file(tmp_path / "newroot" / PROJECT)
    conn = _queue(tmp_path, tmp_path / "oldroot" / PROJECT / moved.name)
    read = []
    contents = dispatch_queue._reel_story_contents(
        conn, _loader(read), now=NOW, fallback_dirs=[tmp_path / "newroot"]
    )
    assert [c.key for c in contents] == [PROJECT]
    assert read == [str(moved)]


def test_the_recorded_path_wins_when_it_exists(tmp_path):
    recorded = _plan_file(tmp_path / "oldroot" / PROJECT)
    _plan_file(tmp_path / "newroot" / PROJECT)
    conn = _queue(tmp_path, recorded)
    read = []
    dispatch_queue._reel_story_contents(
        conn, _loader(read), now=NOW, fallback_dirs=[tmp_path / "newroot"]
    )
    assert read == [str(recorded)]


def test_a_plan_found_nowhere_is_reported_once_across_passes(tmp_path):
    conn = _queue(tmp_path, tmp_path / "gone" / "plan.json")
    alerts = []
    for _ in range(3):
        contents = dispatch_queue._reel_story_contents(
            conn,
            _loader([]),
            now=NOW,
            fallback_dirs=[tmp_path / "newroot"],
            on_unreadable=lambda key, text: meta_surfaces.note_plan_unreadable(
                conn, key, text, alerts.append, NOW
            ),
        )
        assert contents == []
    assert len(alerts) == 1
    assert f"{PROJECT}#7" in alerts[0] and "publish plan" in alerts[0]


def test_without_a_callback_the_skip_is_still_printed(tmp_path, capsys):
    conn = _queue(tmp_path, tmp_path / "gone" / "plan.json")
    assert dispatch_queue._reel_story_contents(conn, _loader([]), now=NOW) == []
    assert "skipped" in capsys.readouterr().out
