"""``queue alerts`` lists red proof receipts with every other kind of alert, in the
same field shape (``cli/handlers/queue_time.py``)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from gomoveshift.cli.handlers import queue_time as handler
from gomoveshift.cli.parser import _build_parser
from gomoveshift.publishing import queue_time
from gomoveshift.publishing.queue import open_queue_db

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _receipt_alert(project, at, platform="instagram", cause="story"):
    return {
        "id": 1, "kind": handler.RECEIPT_RED, "project": project, "short_index": 0,
        "day_link": None, "slot_at": (at - timedelta(hours=1)).isoformat(),
        "reason": f"{platform}: {cause} missing", "cause": cause, "at": at.isoformat(),
        "platforms": [platform], "approval_source": None, "pushed_at": None,
    }  # fmt: skip


def _config(tmp_path):
    return type("C", (), {"seo": type("S", (), {"storage_path": str(tmp_path)})})


def _feed(tmp_path, capsys, kind=None):
    args = type("A", (), {"json": True, "kind": kind})
    assert handler.cmd_queue_alerts(args, _config(tmp_path)) == 0
    return json.loads(capsys.readouterr().out)["alerts"]


def _seed_queue_alert(tmp_path, at, monkeypatch):
    # The item stays open, so its queue alert stays live (no delivery rows to seed).
    monkeypatch.setattr(queue_time, "_finished", lambda conn, project, short_index: False)
    conn = open_queue_db(tmp_path)
    try:
        queue_time.ensure_schema(conn)
        queue_time.record_alert(
            conn, queue_time.PHOTO_POST_WAITING, "day-reel-other", "waiting",
            cause="photo_post", now=at.isoformat(),
        )  # fmt: skip
    finally:
        conn.close()


def test_receipt_red_is_a_kind_the_feed_offers():
    args = _build_parser().parse_args(["queue", "alerts", "--json", "--kind", "receipt_red"])
    assert args.kind == ["receipt_red"]


def test_one_feed_lists_receipt_alerts_with_the_others_newest_first(tmp_path, capsys, monkeypatch):
    seen = {}

    def receipts(conn, *, since):
        seen["since"] = since
        return [_receipt_alert("day-reel-abc", NOW - timedelta(minutes=5))]

    monkeypatch.setattr(handler, "receipt_alerts", receipts)
    monkeypatch.setattr(handler, "_now", lambda: NOW.isoformat())
    _seed_queue_alert(tmp_path, NOW - timedelta(hours=1), monkeypatch)
    alerts = _feed(tmp_path, capsys)
    assert [a["kind"] for a in alerts] == ["receipt_red", queue_time.PHOTO_POST_WAITING]
    assert set(alerts[0]) == set(handler.ALERT_FIELDS)  # the same shape, nothing extra
    assert alerts[0]["cause"] == "story" and alerts[0]["platforms"] == ["instagram"]
    assert seen["since"] == NOW - queue_time.ALERT_TTL


def test_kind_receipt_red_lists_only_receipts_and_other_kinds_leave_them_out(
    tmp_path, capsys, monkeypatch
):
    monkeypatch.setattr(
        handler, "receipt_alerts", lambda conn, *, since: [_receipt_alert("day-reel-abc", NOW)]
    )
    _seed_queue_alert(tmp_path, NOW - timedelta(hours=1), monkeypatch)
    assert [a["kind"] for a in _feed(tmp_path, capsys, ["receipt_red"])] == ["receipt_red"]
    other = _feed(tmp_path, capsys, [queue_time.PHOTO_POST_WAITING])
    assert [a["kind"] for a in other] == [queue_time.PHOTO_POST_WAITING]


def test_the_real_receipt_feed_lists_nothing_for_a_queue_with_no_red_receipt(tmp_path):
    # Before the proof receipt is in the tree it lists nothing; after, a fresh queue
    # has no red receipt. Either way the feed itself never fails.
    conn = open_queue_db(tmp_path)
    try:
        assert handler.receipt_alerts(conn, since=NOW - queue_time.ALERT_TTL) == []
    finally:
        conn.close()
