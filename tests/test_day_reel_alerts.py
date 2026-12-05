"""No failure that waits silently: a day not public is said when the reel is queued, and
a missing push destination is never silent.

* Every queue route asks whether a day reel's journal day is public before it writes
  (``enqueue_from_plan._day_not_public``): one that is not records a ``day_not_public``
  alert at once, pushed once the reel is approved. A refused platform token on that read
  is the pass's to pause, never "not public".
* With no notify URL, ``doctor`` fails ``notify_destination``, ``queue alerts`` and
  ``day-reels pending`` say ``push.configured: false``, and a dispatch pass says it on its
  error lines.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gomoveshift.publishing import day_reels, queue_time
from gomoveshift.publishing.queue import open_queue_db
from tests.test_day_reel_e2e import PROJECT, World
from tests.test_day_reels import DAY_10, FakeDrive, _request, _run
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)

RENDERED_AT = "2026-11-25T23:00:00+00:00"


def _conn(tmp_path):
    return open_queue_db(tmp_path / "queue")


def _alerts(conn, now, kinds=None):
    return queue_time.alerts(conn, now=now, kinds=kinds, prune=False)


# --- a day not public, said when the reel is queued -----------------------------------


def test_a_refused_token_reading_whether_the_day_is_public_is_never_called_not_public(
    tmp_path,
):
    from gomoveshift.publishing import enqueue_from_plan
    from gomoveshift.publishing.facebook_adapter import FacebookAuthBlockedError

    world = World(tmp_path)
    sidecar = world.rows()[0]["sidecar_path"]
    world.conn.close()
    records = json.loads(Path(sidecar).read_text())["shorts"]

    def refused(link):
        raise FacebookAuthBlockedError("(#190) token expired")

    with pytest.raises(FacebookAuthBlockedError):
        enqueue_from_plan._day_not_public(Path(sidecar), records, refused)


def test_a_hand_queue_of_an_approved_reel_whose_day_is_a_draft_alerts_at_once(
    tmp_path, monkeypatch
):
    from tests.test_queue_time import _approve, _queue_cli

    world = World(tmp_path / "render")
    sidecar, sha = world.rows()[0]["sidecar_path"], world.sha
    world.conn.close()
    conn = _conn(tmp_path)
    _approve(conn, sha)  # approved on the day page before it is queued by hand
    conn.close()
    monkeypatch.setattr(day_reels, "journal_day_public", lambda link, timeout_s=20.0: False)
    assert _queue_cli(tmp_path / "queue", "add", sidecar, "--apply") == 0
    conn = _conn(tmp_path)
    try:
        [alert] = _alerts(conn, RENDERED_AT, kinds=[queue_time.DAY_NOT_PUBLIC])
        assert alert["approval_source"] == "day_page" and DAY_10 in alert["reason"]
        assert [a["id"] for a in queue_time.to_push(conn)] == [alert["id"]]
    finally:
        conn.close()


def test_a_day_not_public_alert_recorded_before_the_approve_is_pushed_once_approved(tmp_path):
    """day-reels process queues a reel ahead of its approval: its day-not-public alert
    is recorded unapproved, and the Approve that follows is what makes it pushed (the
    rehearsal's day_never_public drill: else the phone first hears of it at the slot)."""
    from tests.test_queue_time import _approve

    world = World(tmp_path)
    try:
        alert = queue_time.record_alert(
            world.conn, queue_time.DAY_NOT_PUBLIC, PROJECT,
            f"day reel {PROJECT}: its journal day {DAY_10} is not public yet",
            cause="pending", now=RENDERED_AT,
        )  # fmt: skip
        assert alert is not None and alert["approval_source"] is None
        assert queue_time.to_push(world.conn) == []
        _approve(world.conn, world.sha)
        assert [a["id"] for a in queue_time.to_push(world.conn)] == [alert["id"]]
    finally:
        world.conn.close()


# --- the feed ------------------------------------------------------------------------


def test_queue_alerts_json_offers_every_kind():
    from gomoveshift.cli.parser import _build_parser

    for kind in queue_time.ALERT_KINDS:
        args = _build_parser().parse_args(["queue", "alerts", "--json", "--kind", kind])
        assert args.kind == [kind]


# --- a missing notify URL is never silent ---------------------------------------------


@pytest.fixture
def no_push(monkeypatch):
    from gomoveshift.console import notify

    monkeypatch.setattr(notify, "_resolve_destination", lambda: ("", None))


def test_doctor_fails_when_no_alert_can_reach_the_phone(no_push):
    from gomoveshift.cli.handlers.doctor import FAIL, check_notify_destination

    result = check_notify_destination()
    assert result.status == FAIL and "none reaches the phone" in result.detail


def test_doctor_passes_with_a_push_destination(monkeypatch):
    from gomoveshift.cli.handlers.doctor import OK, check_notify_destination
    from gomoveshift.console import notify

    monkeypatch.setattr(notify, "_resolve_destination", lambda: ("https://ntfy.sh/a-topic", "env"))
    assert check_notify_destination().status == OK


def test_queue_alerts_and_day_reels_pending_say_when_alerts_are_not_pushed(
    tmp_path, capsys, no_push
):
    from gomoveshift.cli.handlers import queue_time as handler
    from tests.test_day_reel_e2e import _cli

    _run(tmp_path, FakeDrive({"day10.json": _request()}), photo_post_live=lambda link: None)
    config = type("C", (), {"seo": type("S", (), {"storage_path": str(tmp_path / "queue")})})
    args = type("A", (), {"json": True, "kind": None})
    assert handler.cmd_queue_alerts(args, config) == 0
    push = json.loads(capsys.readouterr().out)["push"]
    assert push["configured"] is False and "none reaches the phone" in push["problem"]
    assert _cli(None, tmp_path, "pending", "--json") == 0
    assert json.loads(capsys.readouterr().out)["push"] == push
    args.json = False
    handler.cmd_queue_alerts(args, config)
    assert "QUEUE_ALERTS_NOT_PUSHED no phone push destination" in capsys.readouterr().out


def test_a_dispatch_pass_with_alerts_it_cannot_push_says_so_on_its_error_lines(tmp_path, no_push):
    from gomoveshift.cli.handlers.dispatch_queue import record_and_push_missed_slots

    _run(tmp_path, FakeDrive({"day10.json": _request()}), photo_post_live=lambda link: None)
    conn = _conn(tmp_path)
    try:
        queue_time.record_alert(
            conn, queue_time.PHOTO_POST_WAITING, PROJECT, "waiting", cause="photo_post",
            now=RENDERED_AT,
        )  # fmt: skip
        errors = []
        assert (
            record_and_push_missed_slots(conn, [], errors, data_dir=tmp_path, now=RENDERED_AT) == 0
        )
        assert errors == [
            "notify: 1 alert(s) not pushed: "
            + __import__("gomoveshift.console.notify", fromlist=["x"]).destination_problem()
        ]
    finally:
        conn.close()
