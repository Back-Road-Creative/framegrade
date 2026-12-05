"""Health rules 24 and 25, found by the rehearsal's drills (2026-12-04): a first comment
that keeps failing only printed a count in the cron log, and a day reel's YouTube Short
moved an hour off its Facebook and Instagram reels with no one told."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import gomoveshift.health.check as check
from gomoveshift.publishing.queue import enqueue, open_queue_db

NOW = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)


def _config(tmp_path):
    return SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path)))


def _row(tmp_path, project, platform, **cols):
    conn = open_queue_db(tmp_path)
    try:
        delivery = enqueue(conn, project, 1, platform, f"h-{project}-{platform}")
        sets = ", ".join(f"{k}=?" for k in cols)
        conn.execute(f"UPDATE deliveries SET {sets} WHERE id=?", (*cols.values(), delivery))  # noqa: S608
        conn.commit()
        return delivery
    finally:
        conn.close()


def _failing(tmp_path, public_at, **more):
    cols = dict(
        status="published",
        published_at=public_at.isoformat(),
        first_comment_text="More on the day page.",
        first_comment_error="500 backendError",
    )
    cols.update(more)  # fmt: skip
    return _row(tmp_path, "day-reel-a", "facebook", **cols)


def test_a_first_comment_failing_past_the_grace_is_told_once_per_post(tmp_path):
    delivery = _failing(tmp_path, NOW - timedelta(hours=3))
    [row] = check.first_comment_failing_rows(_config(tmp_path), NOW, NOW.isoformat())
    assert row["key"] == f"first_comment_failing:{delivery}"
    assert "has not posted" in row["detail"] and "500 backendError" in row["detail"]
    assert check._EVENTS["first_comment_failing"] == "health_first_comment_failing"


def test_a_fresh_failure_a_posted_comment_or_no_queue_is_not_told(tmp_path):
    _failing(tmp_path, NOW - timedelta(minutes=30))
    other = tmp_path / "posted"
    _failing(other, NOW - timedelta(hours=5), first_comment_posted_at=NOW.isoformat())
    assert check.first_comment_failing_rows(_config(tmp_path), NOW, NOW.isoformat()) == []
    assert check.first_comment_failing_rows(_config(other), NOW, NOW.isoformat()) == []
    assert check.first_comment_failing_rows(_config(tmp_path / "none"), NOW, "x") == []


def _reel(tmp_path, slot):
    return _row(tmp_path, "day-reel-b", "youtube", status="queued", scheduled_at=slot.isoformat())


def test_a_day_reel_whose_youtube_hour_is_held_is_told_before_its_slot(tmp_path):
    slot = NOW + timedelta(hours=4)
    _reel(tmp_path, slot)
    _row(tmp_path, "other-short", "youtube", status="uploaded",
         scheduled_at=(slot + timedelta(minutes=20)).isoformat())  # fmt: skip
    [row] = check.day_reel_hour_split_rows(_config(tmp_path), NOW, NOW.isoformat())
    assert row["key"] == "day_reel_hour_split:day-reel-b"
    assert "other-short #1 already holds that hour" in row["detail"]


def test_a_free_hour_or_a_slot_already_due_is_not_told(tmp_path):
    _reel(tmp_path, NOW + timedelta(hours=4))
    _row(tmp_path, "other-short", "youtube", status="uploaded",
         scheduled_at=(NOW + timedelta(hours=6)).isoformat())  # fmt: skip
    assert check.day_reel_hour_split_rows(_config(tmp_path), NOW, NOW.isoformat()) == []
    due = tmp_path / "due"
    _reel(due, NOW - timedelta(minutes=5))
    _row(due, "other-short", "youtube", status="published", scheduled_at=NOW.isoformat())
    assert check.day_reel_hour_split_rows(_config(due), NOW, NOW.isoformat()) == []
