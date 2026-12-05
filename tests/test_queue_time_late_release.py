"""A day reel released late is moved to its next slot, never posted late; due day reels
take their platform's turn first; and a stopped drain's missed slot is pushed once.

``day_reel_gate.reslot_late`` moves an approved reel released after its slot plus
``queue_time.SLOT_MISSED_GRACE`` (any cause: a drain that did not run, a failure at the
slot) to the next free slot after its photo post, with a ``reslotted_late`` alert saying
why. The drain sends due day reels before any backlog Short (``dispatch._pass_order``),
and YouTube's one-Short-an-hour rule never moves a day reel's YouTube row alone. The
console's missed-slot check speaks only for a drain that stopped, once per item, and
records its push so the drain never pushes the same slot again.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from gomoveshift.publishing import day_reel_gate, queue_time
from gomoveshift.publishing.dispatch import drain_queue
from gomoveshift.publishing.enqueue_from_plan import enqueue_from_plan_sidecar
from gomoveshift.publishing.queue import enqueue, open_queue_db
from tests.test_day_reel_e2e import AT_SLOT, PROJECT, Strict, World, _all
from tests.test_day_reels import NEXT_SLOT
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)
from tests.test_queue_time import LATE, _alerts, _approve, _rows, rendered  # noqa: F401 (fixture)

UTC = timezone.utc
WAY_LATE = "2026-11-26T10:05:00+00:00"
NEW_SLOT = ("2026-11-26T18:00:00+00:00", "Thu 26 Nov 2026 18:00 GMT")


@pytest.fixture
def pushes(monkeypatch):
    """Every phone push, by event and project, with no destination in sight."""
    from gomoveshift.console import notify

    sent = []
    monkeypatch.setattr(
        notify,
        "notify",
        lambda event, identity, status: (
            sent.append(
                (event, identity.get("project") or identity.get("_row", {}).get("project_name"))
            )
            or True
        ),
    )
    return sent


# --- a late release is moved, never posted late ------------------------------------


def test_an_approved_reel_whose_drain_did_not_run_is_moved_to_its_next_slot_with_an_alert(
    rendered,  # noqa: F811
):
    _approve(rendered.conn, rendered.sha)
    enqueue_from_plan_sidecar(rendered.conn, rendered.sidecar, route=queue_time.HAND)
    slot_for = Strict("late slot finder", NEW_SLOT)
    # No pass ran for two hours past its slot: released now it would post hours late.
    late = queue_time.before_drain(rendered.conn, WAY_LATE)
    assert [(i.cause, i.approval_source) for i in late] == [("not_run", "day_page")]
    result = drain_queue(
        rendered.conn,
        {p: Strict(f"{p} upload") for p in day_reel_gate.PLATFORMS},
        now=WAY_LATE,
        reel_live_lookup=Strict("live"),
        reel_day_public=Strict("site", *_all(True)),
        reel_slot_for=slot_for,
    )
    assert result.succeeded == 0 and result.reslotted_day_reel == 1, result.errors
    assert {r["scheduled_at"] for r in _rows(rendered.conn)} == {NEW_SLOT[0]}
    [moved] = _alerts(rendered.conn, now=WAY_LATE, kinds=[queue_time.RESLOTTED_LATE])
    assert moved["cause"] == "late_release" and moved["slot_at"] == NEXT_SLOT
    assert "released 125 min after its slot" in moved["reason"]
    assert "no drain pass sent it in time" in moved["reason"] and NEW_SLOT[1] in moved["reason"]
    # Moved, not posted late: its new slot is ahead, so nothing is missed now.
    recorded = queue_time.after_drain(rendered.conn, WAY_LATE, before=late, errors=result.errors)
    assert recorded == []


def test_an_approved_reel_that_failed_at_its_slot_is_moved_never_posted_late(rendered):  # noqa: F811
    _approve(rendered.conn, rendered.sha)
    enqueue_from_plan_sidecar(rendered.conn, rendered.sidecar, route=queue_time.HAND)
    queue_time.record_pass(rendered.conn, AT_SLOT)  # the pass that tried it and failed
    rendered.conn.execute(
        "UPDATE deliveries SET error_class='ConnectionError', error_detail='reset', "
        "next_attempt_at='2026-11-26T09:00:00+00:00', next_attempt_reason='retry_backoff', "
        "attempt_count=1"
    )
    rendered.conn.commit()
    late = queue_time.before_drain(rendered.conn, LATE)
    assert [(i.cause, i.retried) for i in late] == [("error", True)]
    result = drain_queue(
        rendered.conn,
        {p: Strict(f"{p} upload") for p in day_reel_gate.PLATFORMS},
        now=LATE,
        reel_live_lookup=Strict("live"),
        reel_day_public=Strict("site", *_all(True)),
        reel_slot_for=Strict("late slot finder", NEW_SLOT),
    )
    assert result.succeeded == 0 and result.reslotted_day_reel == 1, result.errors
    [moved] = _alerts(rendered.conn, kinds=[queue_time.RESLOTTED_LATE])
    assert "facebook failed (ConnectionError: reset)" in moved["reason"]


def test_the_late_release_grace_is_the_missed_slot_alarms_own_constant(rendered, monkeypatch):  # noqa: F811
    _approve(rendered.conn, rendered.sha)
    enqueue_from_plan_sidecar(rendered.conn, rendered.sidecar, route=queue_time.HAND)
    queue_time.record_pass(rendered.conn, AT_SLOT)
    # Eleven minutes after the slot, a second pass: past a ten-minute grace, it moves...
    monkeypatch.setattr(queue_time, "SLOT_MISSED_GRACE", queue_time.timedelta(minutes=10))
    assert day_reel_gate.reslot_late(
        rendered.conn, PROJECT, now="2026-11-26T08:11:00+00:00",
        slot_for=Strict("late slot finder", NEW_SLOT),
    ) == NEW_SLOT  # fmt: skip


def test_within_the_grace_a_second_pass_still_posts_the_reel_at_its_slot(rendered, monkeypatch):  # noqa: F811
    _approve(rendered.conn, rendered.sha)
    enqueue_from_plan_sidecar(rendered.conn, rendered.sidecar, route=queue_time.HAND)
    queue_time.record_pass(rendered.conn, AT_SLOT)
    monkeypatch.setattr(queue_time, "SLOT_MISSED_GRACE", queue_time.timedelta(minutes=15))
    assert (
        day_reel_gate.reslot_late(
            rendered.conn,
            PROJECT,
            now="2026-11-26T08:11:00+00:00",
            slot_for=Strict("late slot finder"),
        )  # fmt: skip
        is None
    )


# --- due day reels first in a pass ---------------------------------------------------


def test_a_due_day_reel_takes_its_platforms_turn_before_an_older_backlog_short(tmp_path):
    world = World(tmp_path)
    try:
        world.approve()
        # A backlog Short on Facebook, overdue since the day before: oldest slot of all.
        enqueue(world.conn, "drive-backlog", 3, "facebook", "b" * 64,
                scheduled_at="2026-11-25T08:00:00+00:00")  # fmt: skip
        world.conn.commit()
        sent = []
        result = drain_queue(
            world.conn,
            {
                p: (lambda row: sent.append((row["platform"], row["project_name"])))
                for p in day_reel_gate.PLATFORMS
            },  # fmt: skip
            now="2026-11-26T08:00:30+00:00",
            reel_live_lookup=lambda platform, row, record: None,
            reel_day_public=lambda link: True,
            reel_slot_for=Strict("late slot finder"),
        )
        assert ("facebook", PROJECT) in sent and ("facebook", "drive-backlog") not in sent
        assert result.succeeded == 3, result.errors
        backlog = world.conn.execute(
            "SELECT status FROM deliveries WHERE project_name='drive-backlog'"
        ).fetchone()
        assert backlog[0] == "queued"  # its turn is the next pass: one per platform per pass
    finally:
        world.conn.close()


def test_youtubes_one_short_an_hour_never_splits_a_day_reel(tmp_path):
    """A Short already out in the reel's hour once moved the reel's YouTube row alone, so
    Facebook and Instagram posted without it. The reel keeps its slot on all three."""
    from gomoveshift.publishing.queue import transition

    world = World(tmp_path)
    try:
        world.approve()
        other = enqueue(world.conn, "drive-backlog", 3, "youtube", "b" * 64,
                        scheduled_at="2026-11-26T08:20:00+00:00")  # fmt: skip
        transition(
            world.conn, other, "queued", "published", platform_upload_id="v1",
            published_at_source="platform_scheduled",
            platform_published_at="2026-11-26T08:20:00+00:00",
        )  # fmt: skip
        sent = []
        result = drain_queue(
            world.conn,
            {p: (lambda row: sent.append(row["platform"])) for p in day_reel_gate.PLATFORMS},
            now="2026-11-26T08:00:30+00:00",
            reel_live_lookup=lambda platform, row, record: None,
            reel_day_public=lambda link: True,
            reel_slot_for=Strict("late slot finder"),
        )
        assert sorted(sent) == sorted(day_reel_gate.PLATFORMS), result.errors
        assert result.moved_same_hour == 0
        assert {r["scheduled_at"] for r in world.rows() if r["project_name"] == PROJECT} == {
            "2026-11-26T08:00:00+00:00"
        }
    finally:
        world.conn.close()


# --- a stopped drain: one push per missed slot ----------------------------------------


def _item_two_hours_late(tmp_path):
    from datetime import timedelta

    conn = open_queue_db(tmp_path)
    slot = (datetime.now(UTC) - timedelta(hours=2)).replace(microsecond=0)
    for platform in ("facebook", "instagram"):
        enqueue(conn, "drive-x", 1, platform, "h1", scheduled_at=slot.isoformat())
    return conn, slot


def _console(tmp_path):
    from types import SimpleNamespace

    from gomoveshift.console import notify

    notify.check_missed_slots(
        data_dir=tmp_path / "console",
        config=SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path))),
    )


def test_a_stopped_drain_is_pushed_once_per_item_and_never_again_by_the_drain(tmp_path, pushes):
    conn, slot = _item_two_hours_late(tmp_path)  # no drain pass since the slot
    try:
        _console(tmp_path)
        assert pushes == [("slot_missed", "drive-x")]  # one item, not one per platform
        _console(tmp_path)
        # The drain runs again: the same missed slot is on record, so it is not pushed again.
        now = datetime.now(UTC).isoformat()
        queue_time.before_drain(conn, now)
        queue_time.after_drain(conn, now, before=[], errors=[])
        assert queue_time.push_alerts(conn, lambda alert: pushes.append(alert) or True) == 0
        assert pushes == [("slot_missed", "drive-x")]
    finally:
        conn.close()


def test_while_the_drain_runs_its_pass_alone_pushes_a_missed_slot(tmp_path, pushes):
    from datetime import timedelta

    conn, slot = _item_two_hours_late(tmp_path)
    try:
        for minutes in (100, 40):  # the drain ran since the slot and is still running
            queue_time.record_pass(
                conn, (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()
            )
        _console(tmp_path)
        assert pushes == []
        now = datetime.now(UTC).isoformat()
        queue_time.after_drain(conn, now, before=[], errors=[])
        assert len(queue_time.to_push(conn)) == 1
    finally:
        conn.close()
