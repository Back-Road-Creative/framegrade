"""approve() itself checks the day page receipt; an unapproved queued day reel warns early."""
# ruff: noqa: F811

from __future__ import annotations

import pytest

from gomoveshift.cli.handlers import dispatch_queue
from gomoveshift.console import notify
from gomoveshift.publishing import day_reel_gate
from tests.test_day_reel_e2e import (  # noqa: F401 (world is a fixture)
    BEFORE_SLOT,
    PROJECT,
    RECEIPT,
    world,
)
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)

EARLY = "2026-11-25T20:00:00+00:00"  # 12 h before the slot
SOON = "2026-11-26T06:30:00+00:00"  # 1.5 h before the slot


def test_approve_refuses_free_text_evidence(world):
    with pytest.raises(ValueError, match="signed entry"):
        day_reel_gate.approve(
            world.conn, PROJECT, media_sha256=world.sha, evidence="day page receipt (test)",
            now=BEFORE_SLOT,
        )  # fmt: skip
    assert day_reel_gate._decision(world.conn, PROJECT) is None


def test_approve_accepts_a_well_formed_receipt(world):
    day_reel_gate.approve(
        world.conn, PROJECT, media_sha256=world.sha, evidence=RECEIPT, now=BEFORE_SLOT
    )
    assert day_reel_gate._decision(world.conn, PROJECT)["evidence"] == RECEIPT


@pytest.fixture
def pushed(monkeypatch):
    sent = []

    def fake(event, identity, status):
        sent.append(status)
        return True

    monkeypatch.setattr(notify, "notify", fake)
    return sent


def _nudge(world, tmp_path, now):
    return dispatch_queue.push_day_reel_nudges(world.conn, tmp_path / "notify", now=now)


def test_missing_approve_warns_on_first_sight_and_again_within_two_hours(world, pushed, tmp_path):
    assert _nudge(world, tmp_path, EARLY) == 1
    assert len(pushed) == 1 and "needs your Approve on the Approve page" in pushed[0]
    assert "/journeys/" in pushed[0]  # the day page link the row carries
    assert _nudge(world, tmp_path, EARLY) == 0  # no duplicate on later drains
    assert _nudge(world, tmp_path, SOON) == 1  # slot within 2 h: once more
    assert len(pushed) == 2
    assert _nudge(world, tmp_path, SOON) == 0
    assert len(pushed) == 2


def test_first_sight_inside_two_hours_is_one_push(world, pushed, tmp_path):
    assert _nudge(world, tmp_path, SOON) == 1
    assert _nudge(world, tmp_path, SOON) == 0
    assert len(pushed) == 1


def test_an_approved_reel_is_not_nudged(world, pushed, tmp_path):
    day_reel_gate.approve(
        world.conn, PROJECT, media_sha256=world.sha, evidence=RECEIPT, now=BEFORE_SLOT
    )
    assert _nudge(world, tmp_path, EARLY) == 0 and pushed == []


def test_an_undelivered_nudge_stays_due(world, monkeypatch, tmp_path):
    monkeypatch.setattr(notify, "notify", lambda *a: False)
    assert _nudge(world, tmp_path, EARLY) == 0
    sent = []
    monkeypatch.setattr(notify, "notify", lambda e, i, s: sent.append(s) or True)
    assert _nudge(world, tmp_path / "later", EARLY) == 1 and len(sent) == 1
