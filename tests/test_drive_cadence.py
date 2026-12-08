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


# ---- long-form Shorts queued under their base project (no ``_lfNN`` in the name) ----


def _sidecar(tmp_path, project, shorts):
    """A publish-plan sidecar: ``shorts`` is ``{short_index: record fields}``."""
    import json

    path = tmp_path / f"{project}_publish_plan.json"
    path.write_text(
        json.dumps(
            {
                "shorts": [
                    {"project_name": project, "short_index": i, **f} for i, f in shorts.items()
                ]
            }
        ),
        encoding="utf-8",
    )
    return path


def _base_row(conn, path, project, idx, platform, slot):
    rid = _row(conn, project, idx, platform, slot)
    conn.execute("UPDATE deliveries SET sidecar_path=? WHERE id=?", (str(path), rid))
    conn.commit()
    return rid


def test_classify_reads_the_sidecar_record(tmp_path):
    p = _sidecar(
        tmp_path, "nctopa-rec1",
        {18: {"lf_index": 3, "parent_lf_video_id": "abc"}, 4: {"lf_index": 0, "parent_lf_video_id": ""}},
    )  # fmt: skip
    assert dc.classify("nctopa-rec1", p, 18) == dc.DRIVE
    assert dc.classify("nctopa-rec1", p, 4) == dc.OTHER
    assert dc.classify("nctopa-rec1") == dc.OTHER
    assert dc.classify("asset:1a2b", p, 18) == dc.TRIP


def test_classify_unreadable_sidecar_is_other_unless_told_otherwise(tmp_path):
    missing = tmp_path / "gone_publish_plan.json"
    assert dc.classify("proj", missing, 1) == dc.OTHER
    assert dc.classify("proj", missing, 1, unreadable=dc.DRIVE) == dc.DRIVE


def test_refuses_platform_by_record():
    assert dc.refuses_platform("base", "facebook", record={"lf_index": 3})
    assert dc.refuses_platform("base", "facebook", record={"parent_lf_video_id": "x"})
    assert not dc.refuses_platform("base", "facebook", record={"lf_index": 0})
    assert not dc.refuses_platform("base", "facebook", record={})
    assert not dc.refuses_platform("base", "instagram", record={"lf_index": 3})


def test_plan_cancels_base_project_drive_short_on_facebook(conn, tmp_path):
    p = _sidecar(tmp_path, "base", {18: {"lf_index": 3}, 5: {"lf_index": 0}})
    drive = _base_row(conn, p, "base", 18, "facebook", "2026-12-07T15:00:00+00:00")
    _base_row(conn, p, "base", 5, "facebook", "2026-12-07T18:00:00+00:00")
    assert [(m.delivery_id, m.new_slot) for m in dc.plan(conn, NOW)] == [(drive, None)]


def test_gate_caps_base_project_drive_shorts_on_instagram(conn, tmp_path):
    p = _sidecar(tmp_path, "base", {1: {"lf_index": 1}, 2: {"lf_index": 1}, 3: {"lf_index": 0}})
    a = _base_row(conn, p, "base", 1, "instagram", "2026-12-06T09:00:00+00:00")
    b = _base_row(conn, p, "base", 2, "instagram", "2026-12-06T10:00:00+00:00")
    c = _base_row(conn, p, "base", 3, "instagram", "2026-12-06T11:00:00+00:00")
    assert [r["id"] for r in dc.gate(conn, _due(conn, [a, b, c]), NOW)] == [a, c]


def test_gate_lets_a_row_whose_sidecar_is_unreadable_post(conn, tmp_path):
    # A plan on an unmounted drive must not hold the Short: it posts as before the cap.
    a = _base_row(conn, tmp_path / "gone.json", "base", 1, "instagram", "2026-12-06T09:00:00+00:00")
    assert [r["id"] for r in dc.gate(conn, _due(conn, [a]), NOW)] == [a]


def test_plan_never_touches_a_row_whose_sidecar_is_unreadable(conn, tmp_path):
    _base_row(conn, tmp_path / "gone.json", "base", 1, "facebook", "2026-12-07T15:00:00+00:00")
    assert dc.plan(conn, NOW) == []


def test_sidecar_is_read_once_per_run(conn, tmp_path, monkeypatch):
    p = _sidecar(tmp_path, "base", {1: {"lf_index": 1}, 2: {"lf_index": 1}})
    ids = [_base_row(conn, p, "base", i, "facebook", "2026-12-06T09:00:00+00:00") for i in (1, 2)]
    reads = []
    real = dc.Path.read_text
    monkeypatch.setattr(
        dc.Path, "read_text", lambda self, *a, **k: reads.append(self) or real(self, *a, **k)
    )
    dc.gate(conn, _due(conn, ids), NOW)
    assert len(reads) == 1


def test_classify_finds_a_moved_plan_under_the_output_dir(tmp_path, monkeypatch, caplog):
    """A row whose recorded plan path is stale (the run's output moved) resolves through
    the configured output dir, the same lookup the story step uses."""
    import json

    out = tmp_path / "newroot"
    (out / "moved-proj").mkdir(parents=True)
    (out / "moved-proj" / "moved-proj_publish_plan.json").write_text(
        json.dumps({"shorts": [{"project_name": "moved-proj", "short_index": 7, "lf_index": 2}]}),
        encoding="utf-8",
    )
    monkeypatch.setenv("GMS_OUTPUT_DIR", str(out))
    stale = tmp_path / "oldroot" / "moved-proj" / "moved-proj_publish_plan.json"
    with caplog.at_level("WARNING"):
        assert dc.classify("moved-proj", stale, 7) == dc.DRIVE
    assert "cannot read" not in caplog.text


def test_classify_warns_once_when_a_plan_resolves_nowhere(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("GMS_OUTPUT_DIR", str(tmp_path / "empty"))
    stale = tmp_path / "oldroot" / "lost-proj" / "lost-proj_publish_plan.json"
    cache = {}
    with caplog.at_level("WARNING"):
        for _ in range(3):
            assert dc.classify("lost-proj", stale, 1, cache=cache) == dc.OTHER
    assert caplog.text.count("cannot read the publish plan") == 1
