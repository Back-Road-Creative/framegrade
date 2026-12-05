"""Missed-slot alerts for every kind of queued item (``queue_time.before_drain`` /
``after_drain``, ``dispatch_queue.record_and_push_missed_slots``).

An item not out ``SLOT_MISSED_GRACE`` after its slot (or held at it) records one
``slot_missed`` alert per item per slot with its cause, journaled and pushed to the
phone at once as its own push. An approved item whose cause a retry fixes is retried
in the same pass. When a slot counts as missed is read from the drain's own recorded
passes, never an assumed hour.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from gomoveshift.publishing import day_reel_gate, queue_time
from gomoveshift.publishing.dispatch import drain_queue
from gomoveshift.publishing.enqueue_from_plan import enqueue_from_plan_sidecar
from gomoveshift.publishing.queue import enqueue, open_queue_db
from tests.test_day_reel_e2e import AT_SLOT, PROJECT, Strict, World, _all
from tests.test_day_reels import NEXT_SLOT
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)
from tests.test_queue_time import LATE, _alerts, _approve, rendered  # noqa: F401 (fixture)
from tests.test_queue_time_chat import CHAT


def _drain(conn, now, *, uploads=None, live=None, public=None):
    uploads = uploads or {}
    handlers = {p: uploads.get(p) or Strict(f"{p} upload") for p in day_reel_gate.PLATFORMS}
    live = live or Strict("already-live read")
    public = public or Strict("site read")
    result = drain_queue(
        conn,
        {p: (lambda row, h=h: h(row["platform"])) for p, h in handlers.items()},
        now=now,
        reel_live_lookup=lambda platform, row, record: live(platform),
        reel_day_public=lambda link: public(link),
        reel_slot_for=Strict("late slot finder"),
    )
    return result, handlers


def _posting():
    uploads = {p: Strict(f"{p} upload", None) for p in day_reel_gate.PLATFORMS}
    return dict(
        uploads=uploads, live=Strict("live", *_all(None)), public=Strict("site", *_all(True))
    )


def _pass(conn, now, **drain):
    """One dispatch pass as the CLI runs it: retry what a retry fixes, drain, alert."""
    late = queue_time.before_drain(conn, now)
    result, _ = _drain(conn, now, **drain)
    recorded = queue_time.after_drain(conn, now, before=late, errors=result.errors)
    return result, recorded


@pytest.fixture
def pushes(monkeypatch):
    """Every phone push, as (event, identity, text), with no destination in sight."""
    from gomoveshift.console import notify

    sent = []
    monkeypatch.setattr(
        notify, "notify", lambda event, ident, status: sent.append((event, ident, status)) or True
    )
    return sent


def test_a_held_reel_past_its_slot_is_alerted_once_and_pushed_at_once(tmp_path, pushes):
    from gomoveshift.cli.handlers import dispatch_queue

    world = World(tmp_path)
    try:
        result, _ = _drain(world.conn, AT_SLOT)  # held at its slot: not approved
        assert result.held_day_reel == 3
        sent = dispatch_queue.record_and_push_missed_slots(
            world.conn, [], result.errors, data_dir=tmp_path, now=AT_SLOT
        )
        assert sent == 1
        [(event, ident, status)] = pushes
        assert event == "queue_slot_missed" and ident["cause"] == "approval"
        assert "waiting for your approval" in status
        [missed] = _alerts(world.conn, kinds=[queue_time.SLOT_MISSED])
        assert missed["slot_at"] == NEXT_SLOT and missed["cause"] == "approval"
        # The next pass holds it again: no second alert, no second push.
        result, _ = _drain(world.conn, LATE)
        assert (
            dispatch_queue.record_and_push_missed_slots(
                world.conn, [], result.errors, data_dir=tmp_path, now=LATE
            )
            == 0
        )
        assert len(pushes) == 1
        assert len(_alerts(world.conn, kinds=[queue_time.SLOT_MISSED])) == 1
    finally:
        world.conn.close()


def test_a_reel_held_at_its_slot_is_pushed_once_not_as_a_hold_and_an_alert(tmp_path, pushes):
    from gomoveshift.cli.handlers.dispatch_queue import (
        push_day_reel_holds,
        record_and_push_missed_slots,
    )

    world = World(tmp_path)  # never approved: held at its slot
    try:
        late = queue_time.before_drain(world.conn, AT_SLOT)
        result, _ = _drain(world.conn, AT_SLOT)
        assert result.held_day_reel == 3
        record_and_push_missed_slots(
            world.conn, late, list(result.errors), data_dir=tmp_path, now=AT_SLOT
        )
        push_day_reel_holds(world.conn, data_dir=tmp_path)
        assert [(e, i.get("project")) for e, i, _ in pushes] == [("queue_slot_missed", PROJECT)]
        # The next pass: still held for the same cause, nothing new to say.
        record_and_push_missed_slots(
            world.conn, [], [], data_dir=tmp_path, now="2026-11-26T09:05:00+00:00"
        )
        push_day_reel_holds(world.conn, data_dir=tmp_path)
        assert len(pushes) == 1
    finally:
        world.conn.close()


def test_an_unapproved_reel_past_its_slot_is_alerted_and_never_posted(tmp_path):
    world = World(tmp_path)
    try:
        result, recorded = _pass(world.conn, LATE)
        assert result.attempted == 0 and result.succeeded == 0
        assert {r["status"] for r in world.rows()} == {"queued"}
        [alert] = recorded
        assert alert["kind"] == "slot_missed" and alert["cause"] == "approval"
    finally:
        world.conn.close()


def test_the_first_pass_after_a_slot_is_on_time_however_far_past_the_hour(rendered):  # noqa: F811
    """An hourly drain at :05 (or :10) finds every slot ten minutes old: that is its
    first chance, not a miss. Nothing is alerted."""
    _approve(rendered.conn, rendered.sha)
    enqueue_from_plan_sidecar(rendered.conn, rendered.sidecar, route=queue_time.HAND)
    result, recorded = _pass(rendered.conn, LATE, **_posting())
    assert result.succeeded == 3, result.errors
    assert recorded == [] and _alerts(rendered.conn) == []


def test_a_late_item_that_is_not_a_day_reel_is_retried_and_alerted_posted_late(tmp_path):
    conn = open_queue_db(tmp_path)
    try:
        enqueue(conn, "drive-a", 1, "facebook", "h" * 64, scheduled_at=NEXT_SLOT)
        queue_time.record_pass(conn, AT_SLOT)
        conn.execute(
            "UPDATE deliveries SET error_class='ConnectionError', error_detail='reset', "
            "next_attempt_at='2026-11-26T09:00:00+00:00', next_attempt_reason='retry_backoff'"
        )
        conn.commit()
        late = queue_time.before_drain(conn, LATE)
        assert [(i.cause, i.retried, i.approval_source) for i in late] == [
            ("error", True, queue_time.PLAN_REVIEW)
        ]
        result = drain_queue(conn, {"facebook": lambda row: None}, now=LATE)
        assert result.succeeded == 1, result.errors
        [alert] = queue_time.after_drain(conn, LATE, before=late, errors=result.errors)
        assert alert["cause"] == "error" and "retried at" in alert["reason"]
        assert "posted, late" in alert["reason"]
    finally:
        conn.close()


def test_an_unapproved_reel_in_backoff_is_never_retried_early(tmp_path):
    world = World(tmp_path)
    try:
        queue_time.record_pass(world.conn, AT_SLOT)
        world.conn.execute(
            "UPDATE deliveries SET error_class='ConnectionError', "
            "next_attempt_at='2026-11-26T09:00:00+00:00', next_attempt_reason='retry_backoff'"
        )
        world.conn.commit()
        late = queue_time.before_drain(world.conn, LATE)
        assert [i.retryable for i in late] == [False]
        assert {r["next_attempt_at"] for r in world.rows()} == {"2026-11-26T09:00:00+00:00"}
    finally:
        world.conn.close()


def test_a_platform_throttle_is_never_cut_short_by_a_missed_slot(tmp_path):
    conn = open_queue_db(tmp_path)
    try:
        enqueue(conn, "drive-t", 1, "facebook", "h" * 64, scheduled_at=NEXT_SLOT)
        queue_time.record_pass(conn, AT_SLOT)
        conn.execute(
            "UPDATE deliveries SET error_class='MetaRateLimitedError', "
            "next_attempt_at='2026-11-26T09:00:00+00:00', next_attempt_reason='platform_throttle'"
        )
        conn.commit()
        queue_time.before_drain(conn, LATE)
        [row] = [dict(r) for r in conn.execute("SELECT * FROM deliveries")]
        assert row["next_attempt_at"] == "2026-11-26T09:00:00+00:00"
    finally:
        conn.close()


def test_a_paused_platform_still_alerts_its_missed_slot_with_the_pause_as_cause(rendered):  # noqa: F811
    from gomoveshift.publishing.queue import pause_platform

    _approve(rendered.conn, rendered.sha)
    enqueue_from_plan_sidecar(rendered.conn, rendered.sidecar, route=queue_time.HAND)
    pause_platform(rendered.conn, "instagram", reason="instagram refused its access token")
    queue_time.record_pass(rendered.conn, AT_SLOT)
    [alert] = queue_time.after_drain(rendered.conn, LATE, before=[], errors=[])
    assert alert["kind"] == queue_time.SLOT_MISSED and alert["cause"] == "paused"
    assert "instagram is paused (instagram refused its access token)" in alert["reason"]
    assert [a["id"] for a in queue_time.to_push(rendered.conn)] == [alert["id"]]
    # Never retried around the pause: the pause is the platform's, lifted by a person.
    assert [i.retried for i in queue_time.before_drain(rendered.conn, LATE)] == [False]


def test_pending_json_carries_slot_hold_reason_slot_missed_and_alerts(tmp_path, capsys):
    from tests.test_day_reel_e2e import _cli

    world = World(tmp_path)
    try:
        assert _cli(world, tmp_path, "pending", "--json") == 0
        doc = json.loads(capsys.readouterr().out)
        assert doc["schema"] == "gms.day_reels_pending/v1"
        [reel] = doc["reels"]
        assert reel["slot_at"] == NEXT_SLOT
        assert "waiting for your approval" in reel["hold_reason"]
        assert reel["slot_missed"] is True  # the box's clock is long past the test slot
        assert reel["approval_source"] is None
        [alert] = doc["alerts"]
        assert set(alert) == {"kind", "project", "day_link", "slot_at", "reason", "at"}
        assert alert["kind"] == "queued_unapproved" and alert["project"] == PROJECT
    finally:
        world.conn.close()


# --- the drain's real cadence, never an assumed hour --------------------------------


def _passes_every(conn, minutes, count, last):
    end = datetime.fromisoformat(last)
    for i in range(count):
        queue_time.record_pass(conn, (end - timedelta(minutes=minutes * i)).isoformat())


def test_with_a_15_minute_drain_a_slot_with_no_pass_for_25_minutes_is_late(tmp_path):
    conn = open_queue_db(tmp_path)
    try:
        _passes_every(conn, 15, 4, "2026-11-26T07:55:00+00:00")
        assert queue_time.drain_period(conn).total_seconds() == 15 * 60
        assert queue_time.is_late(conn, "2026-11-26T08:00:00+00:00", "2026-11-26T08:25:00+00:00")
    finally:
        conn.close()


def test_with_a_two_hourly_drain_a_slot_90_minutes_old_is_not_missed_yet(tmp_path):
    conn = open_queue_db(tmp_path)
    try:
        _passes_every(conn, 120, 4, "2026-11-26T07:55:00+00:00")
        assert queue_time.drain_period(conn).total_seconds() == 120 * 60
        assert not queue_time.is_late(
            conn, "2026-11-26T08:00:00+00:00", "2026-11-26T09:30:00+00:00"
        )
        assert queue_time.is_late(conn, "2026-11-26T08:00:00+00:00", "2026-11-26T10:06:00+00:00")
    finally:
        conn.close()


def test_a_drain_that_stopped_for_a_day_is_not_read_as_its_cadence(tmp_path):
    conn = open_queue_db(tmp_path)
    try:
        _passes_every(conn, 60, 3, "2026-11-25T07:05:00+00:00")
        queue_time.record_pass(conn, "2026-11-26T07:05:00+00:00")  # back after a day
        assert queue_time.drain_period(conn).total_seconds() == 3600
    finally:
        conn.close()


def _pass_after(conn, now, previous_pass_at, **drain):
    """One pass at ``now`` after the drain's previous pass at ``previous_pass_at``: that
    pass is on record (``queue_time.record_pass``, as its own ``before_drain`` leaves it)."""
    queue_time.record_pass(conn, previous_pass_at)
    late = queue_time.before_drain(conn, now)
    result, _ = _drain(conn, now, **drain)
    recorded = queue_time.after_drain(conn, now, before=late, errors=result.errors)
    return result, recorded


def test_the_first_hourly_pass_after_the_slot_posts_it_on_time(rendered):  # noqa: F811
    """An hourly drain (cron at :05) posts an on-the-hour slot five or more minutes after
    it: the first pass after the slot is on time, not a missed slot (found by the
    rehearsal, 2026-12-04: every day reel raised one)."""
    enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, approved_in_chat=CHAT
    )
    before_slot = "2026-11-26T07:05:30+00:00"  # the previous hourly pass, before the slot
    result, recorded = _pass_after(rendered.conn, LATE, before_slot, **_posting())
    assert result.succeeded == 3, result.errors
    assert recorded == []


def test_a_pass_after_a_pass_that_missed_the_slot_still_alerts(rendered):  # noqa: F811
    """The rehearsal's case under the late-release rule (#817): a day reel a pass after
    its slot did not take is never posted late; it moves to its next slot, and the move
    is alerted (``reslotted_late``) saying no pass sent it in time."""
    enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, approved_in_chat=CHAT
    )
    # A pass ran after the slot and did not take it: the slot was missed.
    after_slot = "2026-11-26T08:06:00+00:00"
    queue_time.record_pass(rendered.conn, after_slot)
    late = queue_time.before_drain(rendered.conn, LATE)
    assert [i.cause for i in late] == ["not_run"]
    new_slot = ("2026-11-26T18:00:00+00:00", "Thu 26 Nov 2026 18:00 GMT")
    result = drain_queue(
        rendered.conn,
        {p: Strict(f"{p} upload") for p in day_reel_gate.PLATFORMS},
        now=LATE,
        reel_live_lookup=Strict("live"),
        reel_day_public=Strict("site", *_all(True)),
        reel_slot_for=Strict("late slot finder", new_slot),
    )
    assert result.succeeded == 0 and result.reslotted_day_reel == 1, result.errors
    [alert] = _alerts(rendered.conn, now=LATE, kinds=[queue_time.RESLOTTED_LATE])
    assert alert["cause"] == "late_release"
    assert "no drain pass sent it in time" in alert["reason"]


def test_a_first_pass_hours_after_the_slot_still_alerts(rendered):  # noqa: F811
    enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, approved_in_chat=CHAT
    )
    much_later = "2026-11-26T10:05:00+00:00"  # the drain stopped for two hours
    result, recorded = _pass_after(
        rendered.conn, much_later, "2026-11-26T07:05:30+00:00", **_posting()
    )
    assert result.succeeded == 3
    [alert] = recorded
    assert alert["cause"] == "not_run"
