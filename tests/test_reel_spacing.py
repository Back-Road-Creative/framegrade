"""Reels keep at least ``REEL_SPACING`` (2 h) apart on each platform: the slot finder
never picks a crowded slot and the queue-time check refuses a booking inside the gap."""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from gomoveshift.publishing import day_reel_schedule, queue_time
from gomoveshift.publishing.queue import open_queue_db

UTC = timezone.utc
T0 = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


def _cadence(*hours):
    return SimpleNamespace(regions={"r": SimpleNamespace(shorts_times=hours)}, tz=ZoneInfo("UTC"))


@pytest.fixture
def conn(tmp_path):
    db = open_queue_db(tmp_path)
    yield db
    db.close()


def _row(conn, project, index, platform, at, status="queued", shadow=0):
    now = "2026-12-05T00:00:00+00:00"
    with conn:
        conn.execute(
            "INSERT INTO deliveries (project_name, short_index, platform, plan_hash, status, "
            "shadow, scheduled_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (project, index, platform, "h", status, shadow, at.isoformat(), now, now),
        )


def test_the_slot_finder_skips_a_slot_one_hour_after_a_taken_one():
    cadence = _cadence(time(12), time(13), time(15))
    assert day_reel_schedule.next_slot(T0, cadence, [T0]) == T0 + timedelta(hours=3)


def test_the_slot_finder_takes_a_slot_two_hours_after_a_taken_one():
    cadence = _cadence(time(12), time(14))
    assert day_reel_schedule.next_slot(T0, cadence, [T0]) == T0 + timedelta(hours=2)


def test_the_slot_finder_skips_a_slot_just_before_a_taken_one():
    cadence = _cadence(time(13), time(16))
    taken = [T0 + timedelta(hours=2)]  # 14:00 taken: 13:00 is 1 h before it
    assert day_reel_schedule.next_slot(T0, cadence, taken) == T0 + timedelta(hours=4)


def test_a_standalone_short_counts_as_taken(conn):
    _row(conn, "enqueue-asset-sheep", 1, "youtube", T0)
    _row(conn, "pipeline-run-9", 3, "facebook", T0 + timedelta(hours=5))
    assert day_reel_schedule.taken_slots(conn) == {T0, T0 + timedelta(hours=5)}


def test_cancelled_failed_and_shadow_rows_hold_no_slot(conn):
    _row(conn, "a", 1, "youtube", T0, status="cancelled")
    _row(conn, "b", 1, "youtube", T0, status="failed_permanent")
    _row(conn, "c", 1, "youtube", T0, shadow=1)
    assert day_reel_schedule.taken_slots(conn) == set()


def test_a_second_reel_one_hour_after_another_on_youtube_is_refused(conn):
    _row(conn, "sheep", 1, "youtube", T0)
    _row(conn, "next", 1, "youtube", T0 + timedelta(hours=1))
    why = day_reel_schedule.spacing_conflict(conn, "next", 1)
    assert why and "sheep short 1" in why and T0.isoformat() in why
    assert (T0 + timedelta(hours=2)).isoformat() in why
    with pytest.raises(queue_time.QueueCheckRefusedError, match="reel spacing"):
        queue_time.check_item(conn, "next", 1, route=queue_time.HAND)


def test_a_reel_two_hours_after_another_is_allowed(conn):
    _row(conn, "sheep", 1, "youtube", T0)
    _row(conn, "next", 1, "youtube", T0 + timedelta(hours=2))
    assert day_reel_schedule.spacing_conflict(conn, "next", 1) is None
    assert not queue_time.check_item(conn, "next", 1, route=queue_time.HAND).problems


def test_the_same_reel_on_three_platforms_at_one_time_is_no_conflict(conn):
    for platform in ("facebook", "instagram", "youtube"):
        _row(conn, "sheep", 1, platform, T0)
    assert day_reel_schedule.spacing_conflict(conn, "sheep", 1) is None


def test_another_platform_does_not_conflict(conn):
    _row(conn, "sheep", 1, "youtube", T0)
    _row(conn, "next", 1, "instagram", T0 + timedelta(minutes=30))
    assert day_reel_schedule.spacing_conflict(conn, "next", 1) is None


def test_a_cancelled_reel_is_ignored(conn):
    _row(conn, "sheep", 1, "youtube", T0, status="cancelled")
    _row(conn, "next", 1, "youtube", T0 + timedelta(hours=1))
    assert day_reel_schedule.spacing_conflict(conn, "next", 1) is None


def test_the_pipeline_route_keeps_the_rows_and_records_an_alert(conn):
    _row(conn, "sheep", 1, "youtube", T0)
    _row(conn, "next", 1, "youtube", T0 + timedelta(hours=1))
    queue_time.ensure_schema(conn)
    out = queue_time.check_item(conn, "next", 1, route=queue_time.PIPELINE)
    assert [p.code for p in out.problems] == ["reel_spacing"]
    assert out.alerts == [queue_time.QUEUE_CHECK_FAILED]
