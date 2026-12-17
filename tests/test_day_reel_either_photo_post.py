"""The reel's time comes from whichever of the day's photo posts (Facebook or
Instagram) the spool confirms live first; with neither confirmed and one parked with
no known outcome, the wait says why at once (findings 66, 53)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from gomoveshift.publishing import day_reel_schedule
from gomoveshift.publishing.queue import enqueue, open_queue_db

UTC = timezone.utc
LINK = "https://gomoveshift.com/journeys/ireland-2026-11/#day-3"


def _spool(tmp_path, rows):
    """rows: (platform, status, published_at)."""
    conn = open_queue_db(tmp_path)
    for i, (platform, status, published) in enumerate(rows):
        row = enqueue(
            conn, f"media-bridge-{i}", 0, platform, f"{i:064x}", first_comment_text=f"Day 3: {LINK}"
        )
        conn.execute(
            "UPDATE deliveries SET status=?, published_at=? WHERE id=?", (status, published, row)
        )
    conn.commit()
    conn.close()
    return tmp_path / "social_queue.sqlite3"


def test_an_instagram_only_day_books_from_its_instagram_post(tmp_path):
    db = _spool(tmp_path, [("instagram", "published", "2026-11-25T10:00:00+00:00")])
    assert day_reel_schedule.photo_post_live_at(LINK, db) == datetime(2026, 11, 25, 10, tzinfo=UTC)


def test_the_earlier_confirmed_post_wins(tmp_path):
    db = _spool(
        tmp_path,
        [
            ("facebook", "published", "2026-11-25T12:00:00+00:00"),
            ("instagram", "published", "2026-11-25T10:30:00+00:00"),
        ],
    )
    assert day_reel_schedule.photo_post_live_at(LINK, db) == datetime(
        2026, 11, 25, 10, 30, tzinfo=UTC
    )


def test_an_unknown_facebook_post_does_not_hold_back_a_live_instagram_post(tmp_path):
    db = _spool(
        tmp_path,
        [
            ("facebook", "needs_operator", None),
            ("instagram", "published", "2026-11-25T10:00:00+00:00"),
        ],
    )
    assert day_reel_schedule.photo_post_live_at(LINK, db) == datetime(2026, 11, 25, 10, tzinfo=UTC)


def test_nothing_confirmed_and_one_parked_says_why_at_once(tmp_path):
    db = _spool(tmp_path, [("facebook", "needs_operator", None)])
    with pytest.raises(day_reel_schedule.PhotoPostUnknownError, match="facebook.*needs a person"):
        day_reel_schedule.photo_post_live_at(LINK, db)


def test_a_post_still_pending_is_just_not_live_yet(tmp_path):
    db = _spool(tmp_path, [("facebook", "queued", None), ("instagram", "queued", None)])
    assert day_reel_schedule.photo_post_live_at(LINK, db) is None


def test_another_days_parked_post_is_not_this_days(tmp_path):
    other = LINK + "0"
    conn = open_queue_db(tmp_path)
    row = enqueue(conn, "media-bridge-x", 0, "facebook", "a" * 64, first_comment_text=other)
    conn.execute("UPDATE deliveries SET status='needs_operator' WHERE id=?", (row,))
    conn.commit()
    conn.close()
    assert day_reel_schedule.photo_post_live_at(LINK, tmp_path / "social_queue.sqlite3") is None
