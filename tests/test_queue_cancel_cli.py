"""``gomoveshift queue cancel``: the audited way to cancel ONE delivery row.

Dry run by default (the queue group's convention); ``--apply`` (alias ``--yes``)
writes. Terminal and live-leased rows are refused with a reason and nothing is written.
Offline: a temp sqlite queue."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers.queue_recover import cmd_queue
from gomoveshift.cli.parser import _build_parser as build_parser
from gomoveshift.publishing.queue import (
    CANCEL_ACTION,
    enqueue,
    open_queue_db,
)


def _config(spool):
    return SimpleNamespace(seo=SimpleNamespace(storage_path=str(spool)))


def _run(spool, *argv):
    args = build_parser().parse_args(["queue", "cancel", *argv])
    return cmd_queue(args, _config(spool))


def _set_status(spool, delivery_id, status):
    conn = open_queue_db(spool)
    conn.execute("UPDATE deliveries SET status=? WHERE id=?", (status, delivery_id))
    conn.commit()
    conn.close()


@pytest.fixture
def spool(tmp_path):
    path = tmp_path / "spool"
    conn = open_queue_db(path)
    enqueue(conn, "proj", 1, "youtube", "h1", scheduled_at="2026-12-09T14:00:00+00:00")
    conn.close()
    return path


def _row(spool, delivery_id=1):
    conn = open_queue_db(spool)
    try:
        return dict(conn.execute("SELECT * FROM deliveries WHERE id=?", (delivery_id,)).fetchone())
    finally:
        conn.close()


def _audits(spool):
    conn = open_queue_db(spool)
    try:
        return [
            dict(r)
            for r in conn.execute("SELECT * FROM response_log WHERE action=?", (CANCEL_ACTION,))
        ]
    finally:
        conn.close()


def test_reason_is_required():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["queue", "cancel", "--id", "1"])


def test_dry_run_writes_nothing(spool, capsys):
    assert _run(spool, "--id", "1", "--reason", "wrong place") == 0
    out = capsys.readouterr().out
    assert "dry run" in out and "delivery 1" in out and "--apply" in out
    assert _row(spool)["status"] != "cancelled"
    assert _audits(spool) == []


@pytest.mark.parametrize("flag", ["--apply", "--yes"])
def test_apply_cancels_and_audits(spool, capsys, flag):
    assert _run(spool, "--id", "1", "--reason", "wrong place", flag) == 0
    out = capsys.readouterr().out
    assert "cancelled delivery 1" in out and "proj#1" in out and "youtube" in out
    assert _row(spool)["status"] == "cancelled"
    (audit,) = _audits(spool)
    detail = json.loads(audit["reason"])
    assert detail["delivery_id"] == 1
    assert detail["reason"] == "wrong place"
    assert detail["from_status"] != "cancelled"


@pytest.mark.parametrize("status", ["published", "failed_permanent", "cancelled"])
def test_terminal_row_refused(spool, capsys, status):
    _set_status(spool, 1, status)
    assert _run(spool, "--id", "1", "--reason", "x", "--apply") == 1
    err = capsys.readouterr().err
    assert "REFUSED" in err and status in err
    assert _row(spool)["status"] == status
    assert _audits(spool) == []


def test_unknown_row_refused(spool, capsys):
    assert _run(spool, "--id", "99", "--reason", "x", "--apply") == 1
    assert "no such delivery" in capsys.readouterr().err


def test_live_lease_refused(spool, capsys):
    conn = open_queue_db(spool)
    conn.execute(
        "UPDATE deliveries SET lease_owner='w', lease_expires_at='2999-01-01T00:00:00+00:00'"
    )
    conn.commit()
    conn.close()
    assert _run(spool, "--id", "1", "--reason", "x", "--apply") == 1
    assert "lease" in capsys.readouterr().err
    assert _row(spool)["status"] != "cancelled"


def test_blank_reason_refused(spool, capsys):
    assert _run(spool, "--id", "1", "--reason", "  ", "--apply") == 1
    assert "reason" in capsys.readouterr().err
    assert _row(spool)["status"] != "cancelled"
