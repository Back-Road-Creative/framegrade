"""Queue-time checks, chat approvals and missed-slot alerts (``publishing/queue_time.py``).

The night this replays: the owner approved the Day 19 reel in a chat; a session
queued it by hand for its slot with no day-page record; the gate held it at the slot,
nobody was told, and the owner was asked for permission again. Here an approval given
once is recorded with the rows and carries to the post, a hand route with no approval
is refused before anything is queued, and a slot that passes unposted is alerted and,
where a retry can fix it, retried in the same pass.
"""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import pytest

from gomoveshift.publishing import day_reel_gate, queue_time
from gomoveshift.publishing.dispatch import drain_queue
from gomoveshift.publishing.enqueue_from_plan import enqueue_from_plan_sidecar
from gomoveshift.publishing.queue import open_queue_db
from tests.test_day_reel_e2e import AT_SLOT, PROJECT, Strict, World, _all
from tests.test_day_reels import NEXT_SLOT
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)

CHAT = (
    "chat message msg_01Day19 by owner at 2026-11-25T21:41:00-07:00: "
    '"Yes, the Day 19 reel is good to go out tonight"'
)
#: Ten minutes past the slot: past the grace.
LATE = "2026-11-26T08:10:00+00:00"


@pytest.fixture
def rendered(tmp_path):
    """A rendered day reel (its sidecar and attestation on disk) and a FRESH queue it
    is not in yet: what a session holds when it queues a reel by hand."""
    world = World(tmp_path / "render")
    sidecar = world.rows()[0]["sidecar_path"]
    world.conn.close()
    conn = open_queue_db(tmp_path / "queue")
    yield SimpleNamespace(conn=conn, sidecar=sidecar, tmp=tmp_path)
    conn.close()


def _rows(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM deliveries ORDER BY id")]


def _alerts(conn, now=LATE, kinds=None):
    return queue_time.alerts(conn, now=now, kinds=kinds, prune=False)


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


def _queue_cli(tmp_path, *argv):
    from gomoveshift.cli.handlers.queue_recover import cmd_queue
    from gomoveshift.cli.parser import _build_parser

    args = _build_parser().parse_args(["queue", *argv])
    return cmd_queue(args, SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path))))


# --- the night, replayed ----------------------------------------------------------


def test_tonight_a_chat_approval_given_once_carries_the_hand_queued_reel_to_its_slot(
    rendered, capsys
):
    # A session queues the rendered reel by hand with the owner's chat approval.
    rc = _queue_cli(
        rendered.tmp / "queue", "add", rendered.sidecar, "--approved-in-chat", CHAT, "--apply"
    )
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "approval chat" in out
    rows = _rows(rendered.conn)
    assert {r["platform"] for r in rows} == set(day_reel_gate.PLATFORMS)
    assert {r["scheduled_at"] for r in rows} == {NEXT_SLOT}
    # Recorded verbatim, bound to this render, in the same write as the rows.
    decision = rendered.conn.execute(
        "SELECT * FROM day_reel_approvals WHERE project_name=?", (PROJECT,)
    ).fetchone()
    assert decision["evidence"] == CHAT and decision["state"] == "approved"
    assert decision["media_sha256"] == day_reel_gate.render_sha256(rows[0])
    # It passes the queue-time check: no alert of any kind.
    assert _alerts(rendered.conn) == []
    # At its slot it posts on all three, asking nobody for anything.
    result, handlers = _drain(rendered.conn, AT_SLOT, **_posting())
    assert result.succeeded == 3, result.errors
    assert {r["status"] for r in _rows(rendered.conn)} == {"published"}
    assert day_reel_gate.pending(rendered.conn, now=AT_SLOT) == []


def test_a_hand_queue_with_no_approval_is_refused_and_queues_nothing(rendered, capsys):
    rc = _queue_cli(rendered.tmp / "queue", "add", rendered.sidecar, "--apply")
    out = capsys.readouterr().out
    assert rc == 2
    assert "refused to queue" in out and "waiting for your approval" in out
    assert "--approved-in-chat" in out and "--await-approval" in out
    assert _rows(rendered.conn) == []
    assert _alerts(rendered.conn) == []


def test_the_library_hand_route_refuses_in_the_same_transaction(rendered):
    with pytest.raises(queue_time.QueueCheckRefusedError) as refused:
        enqueue_from_plan_sidecar(rendered.conn, rendered.sidecar, route=queue_time.HAND)
    assert [p.code for p in refused.value.problems] == ["not_approved"]
    assert _rows(rendered.conn) == []


def test_await_approval_queues_and_records_one_queued_unapproved_alert(rendered, capsys):
    rc = _queue_cli(rendered.tmp / "queue", "add", rendered.sidecar, "--await-approval", "--apply")
    assert rc == 0, capsys.readouterr().out
    assert len(_rows(rendered.conn)) == 3
    [alert] = _alerts(rendered.conn)
    assert alert["kind"] == "queued_unapproved" and alert["project"] == PROJECT
    assert alert["slot_at"] == NEXT_SLOT and alert["approval_source"] is None
    assert alert["platforms"] == sorted(day_reel_gate.PLATFORMS)
    assert alert["day_link"].endswith("#day-10")
    # Queued again: still one alert per reel per slot.
    assert _queue_cli(rendered.tmp / "queue", "add", rendered.sidecar, "--await-approval",
                      "--apply") == 0  # fmt: skip
    assert len(_alerts(rendered.conn)) == 1


def test_the_pipeline_route_queues_ahead_of_approval_and_records_the_alert(tmp_path):
    world = World(tmp_path)  # day-reels process: the pipeline route
    try:
        assert len(world.rows()) == 3
        [alert] = _alerts(world.conn)
        assert alert["kind"] == "queued_unapproved" and alert["cause"] == "approval"
    finally:
        world.conn.close()


def test_an_approved_reel_queues_silently(rendered):
    result = enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, approved_in_chat=CHAT
    )
    assert result.enqueued_count == 3
    [check] = result.checks
    assert check.problems == [] and check.alerts == [] and check.approval_source == "chat"
    assert _alerts(rendered.conn) == []


@pytest.mark.parametrize(
    "evidence",
    [
        "the owner said yes",
        'chat message m1 by owner at 2026-11-25T21:41:00: "yes"',  # no UTC offset
        'chat message m1 by owner at 2026-11-25T21:41:00Z: ""',  # no words
        'chat message m1 by someone at 2026-11-25T21:41:00Z: "yes"',
    ],
)
def test_a_chat_approval_must_be_in_the_exact_form(rendered, evidence):
    with pytest.raises(ValueError):
        enqueue_from_plan_sidecar(
            rendered.conn, rendered.sidecar, route=queue_time.HAND, approved_in_chat=evidence
        )
    assert _rows(rendered.conn) == []


def test_record_approval_from_the_box_takes_a_chat_approval_too(tmp_path, capsys):
    from tests.test_day_reel_e2e import _cli

    world = World(tmp_path)
    try:
        assert _cli(world, tmp_path, "record-approval", "--project", PROJECT,
                    "--sha256", world.sha, "--evidence", CHAT) == 0  # fmt: skip
        assert "(chat: chat message msg_01Day19" in capsys.readouterr().out
        assert day_reel_gate.decision_source(world.conn, PROJECT) == "chat"
    finally:
        world.conn.close()


def test_recovering_a_row_of_an_unapproved_reel_by_hand_is_refused(tmp_path):
    from gomoveshift.publishing.queue import RecoveryRefusedError, recover_terminal_delivery

    world = World(tmp_path)
    try:
        ig = next(r for r in world.rows() if r["platform"] == "instagram")
        world.conn.execute(
            "UPDATE deliveries SET status='failed_permanent' WHERE id=?", (ig["id"],)
        )
        world.conn.commit()
        with pytest.raises(RecoveryRefusedError, match="waiting for your approval"):
            recover_terminal_delivery(world.conn, ig["id"], authorized_by="test", evidence={})
        assert len(world.rows()) == 3  # nothing written
    finally:
        world.conn.close()


# --- missed slots -----------------------------------------------------------------


def _pass(conn, now, **drain):
    """One dispatch pass as the CLI runs it: retry what a retry fixes, drain, alert."""
    late = queue_time.before_drain(conn, now)
    result, handlers = _drain(conn, now, **drain)
    recorded = queue_time.after_drain(conn, now, before=late, errors=result.errors)
    return result, recorded


def test_a_held_reel_past_its_slot_is_alerted_once_and_pushed_at_once(tmp_path, monkeypatch):
    from gomoveshift.cli.handlers import dispatch_queue

    world = World(tmp_path)
    try:
        pushes = []
        monkeypatch.setattr(
            dispatch_queue.notify, "notify", lambda event, ident, status: pushes.append(
                (event, ident, status)
            ) or True,
        )  # fmt: skip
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


#: Two hours past the slot with no pass since: the drain did not run.
WAY_LATE = "2026-11-26T10:05:00+00:00"
NEW_SLOT = ("2026-11-26T18:00:00+00:00", "Thu 26 Nov 2026 18:00 GMT")


def test_the_first_pass_after_a_slot_is_on_time_however_far_past_the_hour(rendered):
    """An hourly drain at :05 (or :10) finds every slot ten minutes old: that is its
    first chance, not a miss. Nothing is alerted and nothing is moved."""
    enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, approved_in_chat=CHAT
    )
    result, recorded = _pass(rendered.conn, LATE, **_posting())
    assert result.succeeded == 3, result.errors
    assert recorded == [] and _alerts(rendered.conn) == []


def test_an_approved_reel_whose_drain_did_not_run_is_moved_to_its_next_slot_with_an_alert(
    rendered,
):
    enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, approved_in_chat=CHAT
    )
    slot_for = Strict("late slot finder", NEW_SLOT)
    # No pass ran for two hours past its slot: released now it would post hours late.
    late = queue_time.before_drain(rendered.conn, WAY_LATE)
    assert [(i.cause, i.approval_source) for i in late] == [("not_run", "chat")]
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


def test_an_approved_reel_that_failed_at_its_slot_is_moved_never_posted_late(rendered):
    enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, approved_in_chat=CHAT
    )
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


def test_the_late_release_grace_is_the_missed_slot_alarms_own_constant(rendered, monkeypatch):
    enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, approved_in_chat=CHAT
    )
    queue_time.record_pass(rendered.conn, AT_SLOT)
    # Eleven minutes after the slot, a second pass: past a ten-minute grace, it moves...
    monkeypatch.setattr(queue_time, "SLOT_MISSED_GRACE", queue_time.timedelta(minutes=10))
    assert day_reel_gate.reslot_late(
        rendered.conn, PROJECT, now="2026-11-26T08:11:00+00:00",
        slot_for=Strict("late slot finder", NEW_SLOT),
    ) == NEW_SLOT  # fmt: skip


def test_within_the_grace_a_second_pass_still_posts_the_reel_at_its_slot(rendered, monkeypatch):
    enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, approved_in_chat=CHAT
    )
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


def test_a_late_item_that_is_not_a_day_reel_is_retried_and_alerted_posted_late(tmp_path):
    """Only an owner-approved day post has a next valid slot to move to; any other item
    late for a cause a retry fixes is retried at once and alerted as posted late."""
    from gomoveshift.publishing.queue import enqueue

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


def test_a_paused_platform_still_alerts_its_missed_slot_with_the_pause_as_cause(rendered):
    from gomoveshift.publishing.queue import pause_platform

    enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, approved_in_chat=CHAT
    )
    pause_platform(rendered.conn, "instagram", reason="instagram refused its access token")
    queue_time.record_pass(rendered.conn, AT_SLOT)
    recorded = queue_time.after_drain(rendered.conn, LATE, before=[], errors=[])
    [alert] = recorded
    assert alert["kind"] == queue_time.SLOT_MISSED and alert["cause"] == "paused"
    assert "instagram is paused (instagram refused its access token)" in alert["reason"]
    assert [a["id"] for a in queue_time.to_push(rendered.conn)] == [alert["id"]]
    # Never retried around the pause: the pause is the platform's, lifted by a person.
    assert [i.retried for i in queue_time.before_drain(rendered.conn, LATE)] == [False]


# --- the feeds --------------------------------------------------------------------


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


def test_queue_alerts_json_carries_every_kind_with_platforms_and_approval_source(rendered, capsys):
    _queue_cli(rendered.tmp / "queue", "add", rendered.sidecar, "--await-approval", "--apply")
    capsys.readouterr()
    assert _queue_cli(rendered.tmp / "queue", "alerts", "--json") == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["schema"] == "gms.queue_alerts/v1"
    [alert] = doc["alerts"]
    assert {"kind", "project", "day_link", "slot_at", "reason", "at", "platforms",
            "approval_source"} <= set(alert)  # fmt: skip
    assert alert["platforms"] == sorted(day_reel_gate.PLATFORMS)


def test_an_alert_goes_once_the_reel_is_posted(rendered):
    enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, await_approval=True
    )
    assert len(_alerts(rendered.conn)) == 1
    day_reel_gate.approve(
        rendered.conn, PROJECT, media_sha256=day_reel_gate.render_sha256(_rows(rendered.conn)[0]),
        evidence=CHAT, now="2026-11-26T07:00:00+00:00",
    )  # fmt: skip
    _drain(rendered.conn, AT_SLOT, **_posting())
    assert queue_time.alerts(rendered.conn, now=AT_SLOT) == []


def test_queue_check_dry_run_reads_the_real_queue_without_writing(rendered, capsys):
    db = rendered.tmp / "queue" / "social_queue.sqlite3"
    _queue_cli(rendered.tmp / "queue", "add", rendered.sidecar, "--await-approval", "--apply")
    capsys.readouterr()
    before = db.read_bytes()
    assert _queue_cli(rendered.tmp / "queue", "check") == 2  # --dry-run is required
    assert _queue_cli(rendered.tmp / "queue", "check", "--dry-run", "--json") == 0
    doc = json.loads(capsys.readouterr().out.splitlines()[-1])
    [item] = doc["items"]
    assert item["project"] == PROJECT and item["verdict"] == "await_approval_only"
    assert [p["code"] for p in item["problems"]] == ["not_approved"]
    assert db.read_bytes() == before


def test_queue_add_without_apply_writes_nothing(rendered, capsys):
    assert _queue_cli(rendered.tmp / "queue", "add", rendered.sidecar,
                      "--approved-in-chat", CHAT) == 0  # fmt: skip
    assert "DRY RUN" in capsys.readouterr().out
    assert _rows(rendered.conn) == []
    with pytest.raises(sqlite3.OperationalError):
        rendered.conn.execute("SELECT 1 FROM day_reel_approvals").fetchall()


def test_a_platform_throttle_is_never_cut_short_by_a_missed_slot(rendered):
    enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, approved_in_chat=CHAT
    )
    rendered.conn.execute(
        "UPDATE deliveries SET error_class='MetaRateLimitedError', "
        "next_attempt_at='2026-11-26T09:00:00+00:00', next_attempt_reason='platform_throttle'"
    )
    rendered.conn.commit()
    queue_time.before_drain(rendered.conn, LATE)
    assert {r["next_attempt_at"] for r in _rows(rendered.conn)} == {"2026-11-26T09:00:00+00:00"}
