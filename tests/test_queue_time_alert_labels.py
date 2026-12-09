"""Two day-reel queue alerts told straight.

* A reel waiting for its slot because the brand has no free slot (``NoReelSlotError``)
  is a ``no_reel_slot`` alert, never "photo post time can't be read".
* A ``day_not_public`` alert goes once the day is public (checked each pass), so the
  Approve that follows is not met by a stale push.
"""

from __future__ import annotations

import pytest

from gomoveshift.cli.parser import _build_parser
from gomoveshift.console import notify
from gomoveshift.publishing import day_reel_schedule, queue_time
from gomoveshift.publishing.queue import open_queue_db
from tests.test_day_reel_e2e import PROJECT, World
from tests.test_day_reels import DAY_10, FakeDrive, _request, _run
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)

NOW = "2026-11-25T23:00:00+00:00"


def _alerts(conn, kinds):
    return queue_time.alerts(conn, now=NOW, kinds=kinds, prune=False)


def test_no_free_reel_slot_is_its_own_alert_not_photo_post_unknown(tmp_path):
    _run(tmp_path, FakeDrive({"day10.json": _request()}), photo_post_live=lambda link: None)
    conn = open_queue_db(tmp_path / "queue")
    try:

        def find(*_args):
            raise day_reel_schedule.NoReelSlotError("no free shorts slot within 30 days of x")

        lines = queue_time.book_day_reels(conn, "2026-11-26T09:15:00+00:00", find)
        assert (
            len(lines) == 1 and "no free" in lines[0] and "photo post" not in lines[0].split(":")[1]
        )
        assert _alerts(conn, [queue_time.PHOTO_POST_UNKNOWN]) == []
        [alert] = _alerts(conn, [queue_time.NO_REEL_SLOT])
        assert alert["project"] == PROJECT and "no free shorts slot" in alert["reason"]
        assert [a["id"] for a in queue_time.to_push(conn)] == [alert["id"]]
    finally:
        conn.close()


def test_the_no_reel_slot_alert_has_a_feed_filter_and_a_push_title():
    args = _build_parser().parse_args(["queue", "alerts", "--kind", "no_reel_slot"])
    assert args.kind == ["no_reel_slot"]
    assert "photo post" not in notify._ALERT_HEADS["no_reel_slot"]


def _day_alert(world):
    return queue_time.record_alert(
        world.conn, queue_time.DAY_NOT_PUBLIC, PROJECT,
        f"day reel {PROJECT}: its journal day {DAY_10} is not public yet",
        cause="pending", now=NOW,
    )  # fmt: skip


def test_a_day_not_public_alert_is_cleared_once_the_day_is_public(tmp_path):
    from tests.test_queue_time import _approve

    world = World(tmp_path)
    try:
        assert _day_alert(world) is not None
        seen = []

        def private(link):
            seen.append(link)
            return False

        assert queue_time.clear_public_day_alerts(world.conn, private) == 0
        assert seen == [DAY_10] and _alerts(world.conn, [queue_time.DAY_NOT_PUBLIC])

        def unreadable(link):
            raise RuntimeError("site down")

        assert queue_time.clear_public_day_alerts(world.conn, unreadable) == 0
        assert _alerts(world.conn, [queue_time.DAY_NOT_PUBLIC])

        assert queue_time.clear_public_day_alerts(world.conn, lambda link: True) == 1
        assert _alerts(world.conn, [queue_time.DAY_NOT_PUBLIC]) == []
        _approve(world.conn, world.sha)  # the Approve no longer pushes the stale alert
        assert queue_time.to_push(world.conn) == []
    finally:
        world.conn.close()
