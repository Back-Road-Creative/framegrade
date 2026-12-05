"""A day reel approved in a chat (``approved_in_chat`` / ``--approved-in-chat``).

The night this replays: the owner approved the Day 19 reel in a chat; a session
queued it by hand for its slot with no day-page record; the gate held it at the slot,
nobody was told, and the owner was asked for permission again. Here the chat approval,
in its exact form, is recorded with the rows in the same write, bound to this render,
and carries the reel to its slot with nobody asked again.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from gomoveshift.publishing import day_reel_gate, day_reels, queue_time
from gomoveshift.publishing.enqueue_from_plan import enqueue_from_plan_sidecar
from gomoveshift.publishing.queue import open_queue_db
from tests.test_day_reel_e2e import AT_SLOT, PROJECT, World
from tests.test_day_reels import NEXT_SLOT
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)
from tests.test_queue_time import _alerts, _post_at_slot, _queue_cli, _rows

CHAT = (
    "chat message msg_01Day19 by owner at 2026-11-25T21:41:00-07:00: "
    '"Yes, the Day 19 reel is good to go out tonight"'
)


@pytest.fixture
def rendered(tmp_path):
    """A rendered day reel and a FRESH queue it is not in yet (as in test_queue_time)."""
    world = World(tmp_path / "render")
    sidecar = world.rows()[0]["sidecar_path"]
    world.conn.close()
    conn = open_queue_db(tmp_path / "queue")
    yield SimpleNamespace(conn=conn, sidecar=sidecar, tmp=tmp_path)
    conn.close()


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
    result = _post_at_slot(rendered.conn)
    assert result.succeeded == 3, result.errors
    assert {r["status"] for r in _rows(rendered.conn)} == {"published"}
    assert day_reel_gate.pending(rendered.conn, now=AT_SLOT) == []


def test_a_refused_hand_queue_names_the_chat_route(rendered, capsys):
    assert _queue_cli(rendered.tmp / "queue", "add", rendered.sidecar, "--apply") == 2
    out = capsys.readouterr().out
    assert "--approved-in-chat" in out and "--await-approval" in out
    assert _rows(rendered.conn) == []


def test_the_library_hand_route_refuses_in_the_same_transaction(rendered):
    with pytest.raises(queue_time.QueueCheckRefusedError) as refused:
        enqueue_from_plan_sidecar(rendered.conn, rendered.sidecar, route=queue_time.HAND)
    assert [p.code for p in refused.value.problems] == ["not_approved"]
    assert _rows(rendered.conn) == []


def test_a_chat_approved_reel_queues_silently(rendered):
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


def test_an_alert_on_a_chat_approved_reel_names_chat_as_its_source(rendered, capsys, monkeypatch):
    # Approved in a chat, but its day page is still a draft: said at once, with the
    # approval's source, in the alerts feed.
    monkeypatch.setattr(day_reels, "journal_day_public", lambda link, timeout_s=20.0: False)
    assert _queue_cli(rendered.tmp / "queue", "add", rendered.sidecar, "--approved-in-chat",
                      CHAT, "--apply") == 0  # fmt: skip
    capsys.readouterr()
    assert _queue_cli(rendered.tmp / "queue", "alerts", "--json") == 0
    [alert] = json.loads(capsys.readouterr().out)["alerts"]
    assert alert["kind"] == queue_time.DAY_NOT_PUBLIC
    assert alert["approval_source"] == "chat"
    assert [a["kind"] for a in queue_time.to_push(rendered.conn)] == [alert["kind"]]
