"""The drain's heartbeat and the alarms that stop a stopped drain or a stuck post going
unnoticed: ``dispatch_stalled`` (health rule 23) and ``delivery_retry_stuck``.

Found by the rehearsal's drills (2026-12-04): the missed-slot check ran inside the drain,
so a drain whose cron stopped missed every slot with no alert at all.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from gomoveshift.cli.handlers.dispatch_queue import cmd_dispatch_queue
from gomoveshift.cli.handlers.queue_recover import cmd_queue
from gomoveshift.health.check import run_check
from gomoveshift.health.store import load_all
from gomoveshift.publishing import dispatch, dispatch_heartbeat
from gomoveshift.publishing.queue import enqueue, open_queue_db

NOW = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)


def _row(tmp_path, slot, status="queued"):
    conn = open_queue_db(tmp_path)
    try:
        delivery = enqueue(conn, "day-reel-x", 1, "facebook", "h1")
        conn.execute(
            "UPDATE deliveries SET scheduled_at=?, status=? WHERE id=?",
            (slot.isoformat(), status, delivery),
        )
        conn.commit()
        return delivery
    finally:
        conn.close()


def _beat(tmp_path, at):
    return dispatch_heartbeat.write_heartbeat(tmp_path, started_at=at, finished_at=at, rc=0)


def test_heartbeat_round_trip_and_staleness(tmp_path):
    assert dispatch_heartbeat.status(tmp_path, NOW)["stale"] is True  # never written
    _beat(tmp_path, NOW - timedelta(minutes=30))
    got = dispatch_heartbeat.status(tmp_path, NOW)
    assert got["stale"] is False and got["age_seconds"] == 1800
    assert got["heartbeat"]["schema"] == dispatch_heartbeat.SCHEMA
    assert dispatch_heartbeat.status(tmp_path, NOW + timedelta(hours=2))["stale"] is True


def test_a_stale_heartbeat_with_a_post_due_is_a_finding(tmp_path):
    _row(tmp_path, NOW + timedelta(hours=3))
    _beat(tmp_path, NOW - timedelta(hours=2))
    found = dispatch_heartbeat.stalled_finding(tmp_path, NOW)
    assert found and found["due"] == 1 and "has not run since" in found["detail"]


def test_a_fresh_heartbeat_or_nothing_due_is_no_finding(tmp_path):
    _row(tmp_path, NOW + timedelta(hours=3))
    _beat(tmp_path, NOW - timedelta(minutes=20))
    assert dispatch_heartbeat.stalled_finding(tmp_path, NOW) is None
    other = tmp_path / "other"
    _row(other, NOW + timedelta(days=3))  # due later than DUE_WITHIN
    assert dispatch_heartbeat.stalled_finding(other, NOW) is None
    published = tmp_path / "done"
    _row(published, NOW + timedelta(hours=1), status="published")
    assert dispatch_heartbeat.stalled_finding(published, NOW) is None


def test_a_drain_that_never_ran_with_a_post_due_is_a_finding(tmp_path):
    _row(tmp_path, NOW + timedelta(hours=1))
    assert "never recorded a pass" in dispatch_heartbeat.stalled_finding(tmp_path, NOW)["detail"]


def _check(tmp_path, notify, now):
    cfg = SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path / "seo")))
    return run_check(
        cfg, incidents_dir=tmp_path / "inc", jobs_dir=tmp_path / "jobs", code_root=tmp_path,
        staging_sha="abc", now=now, notify_fn=notify,
    )  # fmt: skip


def test_health_check_pushes_dispatch_stalled_before_the_slot_and_resolves_it(tmp_path):
    seo = tmp_path / "seo"
    _row(seo, NOW + timedelta(hours=2))
    _beat(seo, NOW - timedelta(hours=3))
    pushes = []
    out = _check(tmp_path, lambda e, i, s: pushes.append((e, s)) or True, NOW)
    assert "dispatch_stalled" in out["pushed"]
    assert pushes[-1][0] == "health_dispatch_stalled" and "drain" in pushes[-1][1]
    _beat(seo, NOW + timedelta(minutes=5))  # the drain is back
    out = _check(tmp_path, lambda e, i, s: True, NOW + timedelta(minutes=10))
    assert "dispatch_stalled" in out["resolved"]


def test_an_apply_pass_writes_the_heartbeat_and_queue_heartbeat_reads_it(tmp_path, capsys):
    drive = SimpleNamespace(
        publishing_route_youtube="off", publishing_route_instagram="off",
        publishing_route_facebook="off", publishing_route_tiktok="off",
        publishing_tiktok_audit_approved=False,
    )  # fmt: skip
    cfg = SimpleNamespace(drive=drive, seo=SimpleNamespace(storage_path=str(tmp_path)))
    assert cmd_dispatch_queue(SimpleNamespace(apply=True, sidecar_dir=None), cfg) == 0
    beat = dispatch_heartbeat.read_heartbeat(tmp_path)
    assert beat and beat["rc"] == 0
    capsys.readouterr()
    assert cmd_queue(SimpleNamespace(queue_action="heartbeat", json=True), cfg) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["stale"] is False and shown["heartbeat"]["finished_at"] == beat["finished_at"]


def test_a_dry_run_writes_no_heartbeat(tmp_path):
    drive = SimpleNamespace(
        publishing_route_youtube="off", publishing_route_instagram="off",
        publishing_route_facebook="off", publishing_route_tiktok="off",
        publishing_tiktok_audit_approved=False,
    )  # fmt: skip
    cfg = SimpleNamespace(drive=drive, seo=SimpleNamespace(storage_path=str(tmp_path)))
    assert cmd_dispatch_queue(SimpleNamespace(apply=False, sidecar_dir=None), cfg) == 0
    assert dispatch_heartbeat.read_heartbeat(tmp_path) is None


def test_a_due_post_failing_pass_after_pass_raises_retry_stuck_then_resolves(tmp_path):
    conn = open_queue_db(tmp_path)
    delivery = enqueue(conn, "day-reel-x", 1, "instagram", "h1")
    conn.execute(
        "UPDATE deliveries SET scheduled_at=?, attempt_count=?, error_class=?, error_detail=? "
        "WHERE id=?",
        ((NOW - timedelta(hours=1)).isoformat(), dispatch.RETRY_STUCK_PASSES,
         "InstagramRetryableError", "upload broke off", delivery),
    )  # fmt: skip
    conn.commit()
    inc = tmp_path / "inc"
    dispatch.sync_media_stall_incidents(conn, NOW.isoformat(), inc)
    rows, _ = load_all(inc)
    assert [r["kind"] for r in rows] == [dispatch.RETRY_STUCK_KIND]
    assert "still failing after 3 passes" in rows[0]["detail"]
    conn.execute("UPDATE deliveries SET status='published' WHERE id=?", (delivery,))
    conn.commit()
    dispatch.sync_media_stall_incidents(conn, NOW.isoformat(), inc)
    rows, _ = load_all(inc)
    assert rows[0]["resolved_at"]
    conn.close()


def test_a_retry_before_its_slot_or_under_the_count_raises_nothing(tmp_path):
    conn = open_queue_db(tmp_path)
    early = enqueue(conn, "day-reel-x", 1, "instagram", "h1")
    few = enqueue(conn, "day-reel-y", 1, "instagram", "h1")
    conn.execute(
        "UPDATE deliveries SET scheduled_at=?, attempt_count=5, error_class='X' WHERE id=?",
        ((NOW + timedelta(hours=1)).isoformat(), early),
    )
    conn.execute(
        "UPDATE deliveries SET scheduled_at=?, attempt_count=2, error_class='X' WHERE id=?",
        ((NOW - timedelta(hours=1)).isoformat(), few),
    )
    conn.commit()
    dispatch.sync_media_stall_incidents(conn, NOW.isoformat(), tmp_path / "inc")
    assert load_all(tmp_path / "inc")[0] == []
    conn.close()
