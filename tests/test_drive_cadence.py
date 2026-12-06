"""The owner's long-form drive cap (Dec 6 2026): Instagram 1 a day, YouTube 1 every other
day, Facebook none, summed across every long-form; trip posts untouched."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from gomoveshift.publishing import drive_cadence as dc
from gomoveshift.publishing.queue import enqueue, open_queue_db

NOW = "2026-12-06T12:00:00+00:00"


@pytest.fixture
def conn(tmp_path):
    c = open_queue_db(tmp_path / "seo")
    try:
        yield c
    finally:
        c.close()


def _row(conn, project, idx, platform, slot, *, status=None, published_at=None, post_id=None):
    rid = enqueue(conn, project, idx, platform, f"h-{project}-{idx}", scheduled_at=slot)
    if status:
        conn.execute(
            "UPDATE deliveries SET status=?, published_at=?, platform_post_id=? WHERE id=?",
            (status, published_at, post_id, rid),
        )
        conn.commit()
    return rid


def _slot(conn, rid):
    return conn.execute("SELECT scheduled_at FROM deliveries WHERE id=?", (rid,)).fetchone()[0]


def _due(conn, ids):
    return [dict(conn.execute("SELECT * FROM deliveries WHERE id=?", (i,)).fetchone()) for i in ids]


def test_owner_cadence_is_the_approved_one():
    caps = dc.OWNER_CADENCE.caps
    assert caps["instagram"] == dc.PlatformCap(1, 1)
    assert caps["youtube"] == dc.PlatformCap(1, 2)
    assert caps["facebook"] == dc.PlatformCap(0, 1)
    assert "tiktok" not in caps
    # The Nov 14 - Dec 5 data showed no spacing or busy-day effect: both off.
    assert dc.OWNER_CADENCE.trip_gap_hours == 0
    assert dc.OWNER_CADENCE.skip_at_trip_posts is None


@pytest.mark.parametrize(
    "name,kind",
    [
        ("mar05_va_pa_lf03", dc.DRIVE),
        ("ireland-2025-09-19_lf01", dc.DRIVE),
        ("day-reel-2026-12-05", dc.TRIP),
        ("asset:1a2b3c4d", dc.TRIP),
        ("proj", dc.OTHER),
        ("lf03_notes", dc.OTHER),
    ],
)
def test_classify_from_project_name(name, kind):
    assert dc.classify(name) == kind


def test_refuses_only_drive_rows_on_zero_cap_platforms():
    assert dc.refuses_platform("x_lf01", "facebook")
    assert not dc.refuses_platform("x_lf01", "instagram")
    assert not dc.refuses_platform("day-reel-2026-12-05", "facebook")


def test_gate_caps_instagram_at_one_a_day_across_long_forms(conn):
    a = _row(conn, "a_lf01", 0, "instagram", "2026-12-06T09:00:00+00:00")
    b = _row(conn, "b_lf02", 0, "instagram", "2026-12-06T10:00:00+00:00")
    c = _row(conn, "c_lf01", 0, "instagram", "2026-12-06T11:00:00+00:00")
    trip = _row(conn, "day-reel-2026-12-06", 0, "instagram", "2026-12-06T08:00:00+00:00")
    kept = {r["id"] for r in dc.gate(conn, _due(conn, [a, b, c, trip]), NOW)}
    assert kept == {a, trip}


def test_gate_counts_a_drive_short_already_published_today(conn):
    _row(
        conn,
        "a_lf01",
        0,
        "instagram",
        "2026-12-06T07:00:00+00:00",
        status="published",
        published_at="2026-12-06T07:01:00+00:00",
        post_id="p1",
    )
    b = _row(conn, "b_lf01", 0, "instagram", "2026-12-06T10:00:00+00:00")
    assert dc.gate(conn, _due(conn, [b]), NOW) == []


def test_gate_youtube_every_other_day(conn):
    _row(
        conn,
        "a_lf01",
        0,
        "youtube",
        "2026-12-05T15:00:00+00:00",
        status="published",
        published_at="2026-12-05T15:00:00+00:00",
        post_id="v1",
    )
    b = _row(conn, "b_lf01", 0, "youtube", "2026-12-06T10:00:00+00:00")
    assert dc.gate(conn, _due(conn, [b]), NOW) == []
    assert [r["id"] for r in dc.gate(conn, _due(conn, [b]), "2026-12-07T12:00:00+00:00")] == [b]


def test_gate_never_lets_a_drive_short_onto_facebook(conn):
    a = _row(conn, "a_lf01", 0, "facebook", "2026-12-06T10:00:00+00:00")
    trip = _row(conn, "day-reel-2026-12-06", 0, "facebook", "2026-12-06T10:00:00+00:00")
    assert [r["id"] for r in dc.gate(conn, _due(conn, [a, trip]), NOW)] == [trip]


def test_select_due_runs_the_gate(conn):
    from gomoveshift.publishing.dispatch import _select_due

    a = _row(conn, "a_lf01", 0, "instagram", "2026-12-06T09:00:00+00:00")
    b = _row(conn, "b_lf01", 0, "instagram", "2026-12-06T10:00:00+00:00")
    ids = {r["id"] for r in _select_due(conn, NOW)}
    assert a in ids and b not in ids


def test_plan_rolls_extra_drive_shorts_forward_never_drops(conn):
    a = _row(conn, "a_lf01", 0, "instagram", "2026-12-06T15:00:00+00:00")
    b = _row(conn, "b_lf01", 0, "instagram", "2026-12-06T16:00:00+00:00")
    c = _row(conn, "c_lf01", 0, "instagram", "2026-12-06T17:00:00+00:00")
    moves = {m.delivery_id: m for m in dc.plan(conn, NOW)}
    assert a not in moves
    assert moves[b].new_slot == "2026-12-07T16:00:00+00:00"
    assert moves[c].new_slot == "2026-12-08T17:00:00+00:00"


def test_plan_youtube_spaces_two_days(conn):
    a = _row(conn, "a_lf01", 0, "youtube", "2026-12-06T15:00:00+00:00")
    b = _row(conn, "a_lf01", 1, "youtube", "2026-12-07T15:00:00+00:00")
    c = _row(conn, "b_lf01", 0, "youtube", "2026-12-07T19:00:00+00:00")
    moves = {m.delivery_id: m.new_slot for m in dc.plan(conn, NOW)}
    assert a not in moves
    assert moves[b] == "2026-12-08T15:00:00+00:00"
    assert moves[c] == "2026-12-10T19:00:00+00:00"


def test_plan_keeps_two_hours_from_other_posts_on_the_platform(conn):
    _row(conn, "a_lf01", 0, "youtube", "2026-12-06T15:00:00+00:00")
    _row(conn, "day-reel-2026-12-08", 0, "youtube", "2026-12-08T15:00:00+00:00")
    b = _row(conn, "b_lf01", 0, "youtube", "2026-12-06T15:30:00+00:00")
    moves = {m.delivery_id: m.new_slot for m in dc.plan(conn, NOW)}
    assert moves[b] == "2026-12-08T17:30:00+00:00"


def test_plan_cancels_queued_facebook_drive_rows(conn):
    a = _row(conn, "a_lf01", 0, "facebook", "2026-12-07T15:00:00+00:00")
    moves = dc.plan(conn, NOW)
    assert [(m.delivery_id, m.new_slot) for m in moves] == [(a, None)]


def test_plan_never_moves_a_committed_row(conn):
    up = _row(
        conn,
        "a_lf01",
        0,
        "youtube",
        "2026-12-07T15:00:00+00:00",
        status="queued",
        post_id="vid-uploaded",
    )
    b = _row(conn, "b_lf01", 0, "youtube", "2026-12-06T18:00:00+00:00")
    moves = {m.delivery_id: m.new_slot for m in dc.plan(conn, NOW)}
    assert up not in moves
    # 1 per 2 days with the uploaded one on the 7th: the 6th is inside that window too.
    assert moves[b] == "2026-12-09T18:00:00+00:00"


def test_apply_writes_moves_and_cancels(conn):
    _row(conn, "a_lf01", 0, "instagram", "2026-12-06T15:00:00+00:00")
    b = _row(conn, "b_lf01", 0, "instagram", "2026-12-06T16:00:00+00:00")
    f = _row(conn, "a_lf01", 0, "facebook", "2026-12-06T16:00:00+00:00")
    dc.apply(conn, NOW)
    assert _slot(conn, b) == "2026-12-07T16:00:00+00:00"
    status = conn.execute("SELECT status FROM deliveries WHERE id=?", (f,)).fetchone()[0]
    assert status == "cancelled"
    assert dc.plan(conn, NOW) == []  # settled: a second pass moves nothing


def test_apply_without_write_changes_nothing(conn):
    _row(conn, "a_lf01", 0, "instagram", "2026-12-06T15:00:00+00:00")
    b = _row(conn, "b_lf01", 0, "instagram", "2026-12-06T16:00:00+00:00")
    assert len(dc.apply(conn, NOW, write=False)) == 1
    assert _slot(conn, b) == "2026-12-06T16:00:00+00:00"


def test_overdue_drive_row_inside_the_cap_keeps_its_slot(conn):
    a = _row(conn, "a_lf01", 0, "instagram", "2026-12-06T09:00:00+00:00")
    assert dc.plan(conn, NOW) == []
    assert [r["id"] for r in dc.gate(conn, _due(conn, [a]), NOW)] == [a]


def test_spacing_rule_when_turned_on(conn):
    cad = dc.DriveCadence(caps={"instagram": dc.PlatformCap(5, 1)}, trip_gap_hours=3)
    a = _row(conn, "a_lf01", 0, "instagram", "2026-12-06T11:00:00+00:00")
    trips = lambda p: [datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)]  # noqa: E731
    assert dc.gate(conn, _due(conn, [a]), NOW, cadence=cad, trip_times=trips) == []
    later = lambda p: [datetime(2026, 12, 6, 6, 0, tzinfo=timezone.utc)]  # noqa: E731
    assert [
        r["id"] for r in dc.gate(conn, _due(conn, [a]), NOW, cadence=cad, trip_times=later)
    ] == [a]


def test_spacing_on_holds_drive_rows_when_photo_spool_unreadable(conn, monkeypatch):
    monkeypatch.delenv("GMS_PHOTO_POST_QUEUE_DB", raising=False)
    cad = dc.DriveCadence(caps={"instagram": dc.PlatformCap(5, 1)}, skip_at_trip_posts=2)
    a = _row(conn, "a_lf01", 0, "instagram", "2026-12-06T11:00:00+00:00")
    assert dc.gate(conn, _due(conn, [a]), NOW, cadence=cad) == []


def test_gate_leaves_a_queue_with_no_drive_rows_untouched_and_never_parses_now():
    """``_select_due`` callers may pass any string as ``now`` (one existing test passes a
    truncated timestamp to compare strictly before a due time); the gate must not read it
    when there is nothing for it to decide."""
    due = [
        {"id": 1, "platform": "instagram", "project_name": "day-reel-2026-12-06"},
        {"id": 2, "platform": "facebook", "project_name": "asset:photo-1"},
    ]
    assert dc.gate(None, due, "2026-08-23T00:01:00+00:0") is due
