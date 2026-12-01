"""``queue accept-missing``: the operator's "leave it gone" for a ``missing_remote`` row.

Delivery 29 (2026-12-01): a YouTube video marked uploaded that the channel no
longer returns. ``recover-terminal`` (a re-upload) was the only way to clear the
validate problem, so a video deliberately left off the channel failed validate
for ever. Accepting writes one audit row, touches nothing remote and leaves a
later re-upload possible. Synthetic ids only."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers.pub_status import validate_restored_state
from gomoveshift.cli.handlers.queue_recover import cmd_queue
from gomoveshift.cli.parser import _build_parser
from gomoveshift.publishing.queue import (
    accept_missing_remote,
    check_recoverable,
    enqueue,
    mark_missing_remote,
    missing_remote_accepted,
    open_queue_db,
    transition,
)

NOW = "2026-12-01T09:00:00+00:00"
GONE = "SYNTHGONE29"


@pytest.fixture
def conn(tmp_path):
    c = open_queue_db(tmp_path / "seo")
    try:
        yield c
    finally:
        c.close()


def _gone(conn, short_index=0, video_id=GONE):
    delivery_id = enqueue(conn, "proj", short_index, "youtube", f"hash-{short_index}")
    transition(
        conn,
        delivery_id,
        "queued",
        "published",
        platform_upload_id=video_id,
        published_at_source="platform_confirmed",
    )
    assert mark_missing_remote(conn, delivery_id, evidence={}, now=NOW)
    return delivery_id


def _row(conn, delivery_id):
    return conn.execute("SELECT * FROM deliveries WHERE id=?", (delivery_id,)).fetchone()


def test_accepting_clears_validate_and_leaves_the_row_as_the_receipt(conn, tmp_path):
    delivery_id = _gone(conn)
    before = dict(_row(conn, delivery_id))

    assert accept_missing_remote(conn, delivery_id, authorized_by="Joe, 2026-12-01", now=NOW)

    assert missing_remote_accepted(conn, delivery_id)
    assert dict(_row(conn, delivery_id)) == before
    assert validate_restored_state(conn, str(tmp_path / "credentials"), now=NOW) == []


def test_validate_names_both_ways_out_until_one_is_taken(conn, tmp_path):
    delivery_id = _gone(conn)
    (problem,) = validate_restored_state(conn, str(tmp_path / "credentials"), now=NOW)
    assert "recover-terminal" in problem.detail
    assert f"accept-missing --id {delivery_id}" in problem.detail


def test_only_one_unrecovered_missing_remote_row_is_accepted_once(conn):
    delivery_id = _gone(conn)
    live = enqueue(conn, "proj", 1, "youtube", "hash-1")
    assert not accept_missing_remote(conn, live, authorized_by="Joe", now=NOW)
    assert not accept_missing_remote(conn, 999, authorized_by="Joe", now=NOW)
    assert accept_missing_remote(conn, delivery_id, authorized_by="Joe", now=NOW)
    assert not accept_missing_remote(conn, delivery_id, authorized_by="Joe", now=NOW)
    with pytest.raises(ValueError):
        accept_missing_remote(conn, _gone(conn, 2, "SYNTHGONE30"), authorized_by=" ", now=NOW)


def test_a_re_upload_stays_possible_after_accepting(conn):
    delivery_id = _gone(conn)
    accept_missing_remote(conn, delivery_id, authorized_by="Joe", now=NOW)
    assert check_recoverable(conn, delivery_id)["id"] == delivery_id


def test_cli_dry_runs_unless_applied_and_refuses_other_rows(tmp_path, capsys):
    storage = tmp_path / "seo"
    c = open_queue_db(storage)
    delivery_id = _gone(c)
    live = enqueue(c, "proj", 1, "youtube", "hash-1")
    c.close()
    config = SimpleNamespace(seo=SimpleNamespace(storage_path=str(storage)))
    parser = _build_parser()
    base = ["queue", "accept-missing", "--authorized-by", "Joe, 2026-12-01", "--id"]

    assert cmd_queue(parser.parse_args([*base, str(delivery_id)]), config) == 0
    assert "dry run" in capsys.readouterr().out
    c = open_queue_db(storage)
    try:
        assert not missing_remote_accepted(c, delivery_id)
    finally:
        c.close()

    assert cmd_queue(parser.parse_args([*base, str(delivery_id), "--apply"]), config) == 0
    assert "gone for good" in capsys.readouterr().out
    assert cmd_queue(parser.parse_args([*base, str(delivery_id), "--apply"]), config) == 1
    assert cmd_queue(parser.parse_args([*base, str(live), "--apply"]), config) == 1
    c = open_queue_db(storage)
    try:
        assert missing_remote_accepted(c, delivery_id)
        assert _row(c, live)["status"] == "queued"
    finally:
        c.close()
