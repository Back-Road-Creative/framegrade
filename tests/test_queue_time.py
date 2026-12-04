"""Queue-time checks (``publishing/queue_time.py``).

The night this replays: a session queued the Day 19 reel by hand for its slot with no
approval on record; the gate held it at the slot and nobody was told. Here the same
checks run when the rows are written, inside that transaction: a hand route with no
approval is refused before anything is queued, a pipeline route queues and records an
alert, and an approved reel queues silently.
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
from tests.test_day_reel_e2e import AT_SLOT, BEFORE_SLOT, PROJECT, Strict, World, _all
from tests.test_day_reels import NEXT_SLOT
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)

#: Ten minutes past the slot.
LATE = "2026-11-26T08:10:00+00:00"


@pytest.fixture
def rendered(tmp_path):
    """A rendered day reel (its sidecar and attestation on disk) and a FRESH queue it
    is not in yet: what a session holds when it queues a reel by hand."""
    world = World(tmp_path / "render")
    sidecar = world.rows()[0]["sidecar_path"]
    sha = world.sha
    world.conn.close()
    conn = open_queue_db(tmp_path / "queue")
    yield SimpleNamespace(conn=conn, sidecar=sidecar, sha=sha, tmp=tmp_path)
    conn.close()


def _rows(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM deliveries ORDER BY id")]


def _alerts(conn, now=LATE, kinds=None):
    return queue_time.alerts(conn, now=now, kinds=kinds, prune=False)


def _approve(conn, sha):
    day_reel_gate.ensure_schema(conn)
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO day_reel_approvals VALUES (?,?,?,?,?)",
            (PROJECT, day_reel_gate.APPROVED, sha, "day page receipt (test)", BEFORE_SLOT),
        )


def _post_at_slot(conn):
    uploads = {p: Strict(f"{p} upload", None) for p in day_reel_gate.PLATFORMS}
    live, public = Strict("live", *_all(None)), Strict("site", *_all(True))
    return drain_queue(
        conn,
        {p: (lambda row, h=h: h(row["platform"])) for p, h in uploads.items()},
        now=AT_SLOT,
        reel_live_lookup=lambda platform, row, record: live(platform),
        reel_day_public=lambda link: public(link),
        reel_slot_for=Strict("late slot finder"),
    )


def test_a_hand_queue_with_no_approval_is_refused_and_queues_nothing(rendered):
    with pytest.raises(queue_time.QueueCheckRefusedError) as refused:
        enqueue_from_plan_sidecar(rendered.conn, rendered.sidecar, route=queue_time.HAND)
    assert [p.code for p in refused.value.problems] == ["not_approved"]
    message = str(refused.value)
    assert "waiting for your approval" in message and "--await-approval" in message
    # The refusal rolled back the rows written in the same transaction.
    assert _rows(rendered.conn) == []
    assert _alerts(rendered.conn) == []


def test_await_approval_queues_and_records_one_queued_unapproved_alert(rendered):
    result = enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, await_approval=True
    )
    assert result.enqueued_count == 3
    [check] = result.checks
    assert check.alerts == [queue_time.QUEUED_UNAPPROVED] and check.approval_source is None
    [alert] = _alerts(rendered.conn)
    assert alert["kind"] == "queued_unapproved" and alert["project"] == PROJECT
    assert alert["cause"] == "approval"
    assert alert["slot_at"] == NEXT_SLOT and alert["approval_source"] is None
    assert alert["platforms"] == sorted(day_reel_gate.PLATFORMS)
    assert alert["day_link"].endswith("#day-10")
    # Queued again: still one alert per reel per slot.
    enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, await_approval=True
    )
    assert len(_alerts(rendered.conn)) == 1


def test_the_pipeline_route_queues_ahead_of_approval_and_records_the_alert(tmp_path):
    world = World(tmp_path)  # day-reels process: the pipeline route
    try:
        assert len(world.rows()) == 3
        [alert] = _alerts(world.conn)
        assert alert["kind"] == "queued_unapproved" and alert["cause"] == "approval"
    finally:
        world.conn.close()


def test_an_approved_reel_queues_silently_and_posts_at_its_slot(rendered):
    _approve(rendered.conn, rendered.sha)
    result = enqueue_from_plan_sidecar(rendered.conn, rendered.sidecar, route=queue_time.HAND)
    assert result.enqueued_count == 3
    [check] = result.checks
    assert check.problems == [] and check.alerts == [] and check.approval_source == "day_page"
    assert _alerts(rendered.conn) == []
    result = _post_at_slot(rendered.conn)
    assert result.succeeded == 3, result.errors


def test_a_reel_approved_for_another_render_is_refused_as_rerendered(rendered):
    _approve(rendered.conn, "0" * 64)
    with pytest.raises(queue_time.QueueCheckRefusedError) as refused:
        enqueue_from_plan_sidecar(rendered.conn, rendered.sidecar, route=queue_time.HAND)
    assert [p.code for p in refused.value.problems] == ["rerendered"]
    assert _rows(rendered.conn) == []


def test_a_discarded_reel_is_refused_even_with_await_approval(rendered):
    day_reel_gate.ensure_schema(rendered.conn)
    with rendered.conn:
        rendered.conn.execute(
            "INSERT OR REPLACE INTO day_reel_approvals VALUES (?,?,?,?,?)",
            (PROJECT, day_reel_gate.DISCARDED, "", "day page", BEFORE_SLOT),
        )
    with pytest.raises(queue_time.QueueCheckRefusedError) as refused:
        enqueue_from_plan_sidecar(
            rendered.conn, rendered.sidecar, route=queue_time.HAND, await_approval=True
        )
    assert [p.code for p in refused.value.problems] == ["discarded"]
    assert _rows(rendered.conn) == []


def test_a_shadow_queue_is_a_rehearsal_and_is_not_checked(rendered):
    result = enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, shadow=True
    )
    assert result.enqueued_count == 3 and result.checks == ()
    assert _alerts(rendered.conn) == []


def test_an_unknown_route_is_refused(rendered):
    with pytest.raises(ValueError, match="route must be one of"):
        enqueue_from_plan_sidecar(rendered.conn, rendered.sidecar, route="side-door")
    assert _rows(rendered.conn) == []


def test_an_alert_goes_once_the_reel_is_posted(rendered):
    enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, await_approval=True
    )
    assert len(_alerts(rendered.conn)) == 1
    _approve(rendered.conn, rendered.sha)
    assert _post_at_slot(rendered.conn).succeeded == 3
    assert queue_time.alerts(rendered.conn, now=AT_SLOT) == []


def test_an_alert_goes_after_its_time_to_live(rendered):
    enqueue_from_plan_sidecar(rendered.conn, rendered.sidecar)  # the pipeline route
    [alert] = _alerts(rendered.conn)
    old = queue_time._when(alert["at"]) + queue_time.ALERT_TTL
    assert queue_time.alerts(rendered.conn, now=old.isoformat()) == []
    assert rendered.conn.execute("SELECT COUNT(*) FROM queue_alerts").fetchone()[0] == 0


def test_the_hand_route_prints_each_check(rendered, capsys):
    from gomoveshift.cli.handlers.enqueue_asset import print_checks

    result = enqueue_from_plan_sidecar(
        rendered.conn, rendered.sidecar, route=queue_time.HAND, await_approval=True
    )
    print_checks(result.checks)
    out = capsys.readouterr().out
    assert f"queue check {PROJECT} short " in out and ": approval none yet" in out
    assert "alert recorded: queued_unapproved" in out
    assert "held at its slot unless cleared: day reel" in out


# --- the queue's own commands: add, alerts, check --dry-run; recovery -------------


def _queue_cli(tmp_path, *argv):
    from gomoveshift.cli.handlers.queue_recover import cmd_queue
    from gomoveshift.cli.parser import _build_parser

    args = _build_parser().parse_args(["queue", *argv])
    return cmd_queue(args, SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path))))


def test_queue_add_with_no_approval_is_refused_and_queues_nothing(rendered, capsys):
    rc = _queue_cli(rendered.tmp / "queue", "add", rendered.sidecar, "--apply")
    out = capsys.readouterr().out
    assert rc == 2
    assert "refused to queue" in out and "waiting for your approval" in out
    assert "--await-approval" in out
    assert _rows(rendered.conn) == []
    assert _alerts(rendered.conn) == []


def test_queue_add_without_apply_writes_nothing(rendered, capsys):
    assert _queue_cli(rendered.tmp / "queue", "add", rendered.sidecar, "--await-approval") == 0
    assert "DRY RUN" in capsys.readouterr().out
    assert _rows(rendered.conn) == []
    with pytest.raises(sqlite3.OperationalError):
        rendered.conn.execute("SELECT 1 FROM queue_alerts").fetchall()


def test_queue_alerts_json_carries_platforms_and_approval_source(rendered, capsys):
    _queue_cli(rendered.tmp / "queue", "add", rendered.sidecar, "--await-approval", "--apply")
    capsys.readouterr()
    assert _queue_cli(rendered.tmp / "queue", "alerts", "--json") == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["schema"] == "gms.queue_alerts/v1"
    [alert] = doc["alerts"]
    assert {"kind", "project", "day_link", "slot_at", "reason", "at", "platforms",
            "approval_source"} <= set(alert)  # fmt: skip
    assert alert["kind"] == "queued_unapproved"
    assert alert["platforms"] == sorted(day_reel_gate.PLATFORMS)
    assert _queue_cli(rendered.tmp / "queue", "alerts", "--kind", "queue_check_failed") == 0
    assert "QUEUE_ALERTS none" in capsys.readouterr().out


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
        # The slot refill is the pipeline route: it recovers the row and records the alert.
        new_id = recover_terminal_delivery(
            world.conn, ig["id"], authorized_by="test", evidence={}, route="pipeline"
        )
        assert len(world.rows()) == 4 and new_id
        assert {a["kind"] for a in _alerts(world.conn)} == {"queued_unapproved"}
    finally:
        world.conn.close()
