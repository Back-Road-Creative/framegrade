"""``gomoveshift queue receipt`` and ``queue receipt-check``, the stories each kind needs,
and the phone push of a red receipt. Every platform is a fake."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers import queue_receipt
from gomoveshift.cli.handlers.queue_recover import cmd_queue
from gomoveshift.publishing import post_receipt as pr
from gomoveshift.publishing import post_receipt_store as store
from gomoveshift.publishing.queue import open_queue_db

from post_receipt_fakes import (
    NOW,
    PROJECT,
    all_stories,
    queue_conn,
    fake_visual,
    readers,
    seed_item,
)


@pytest.fixture
def conn(tmp_path):
    yield from queue_conn(tmp_path)


def _config(tmp_path):
    return SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path / "seo")))


def _args(**over):
    base = {"queue_action": "receipt", "item": None, "latest": False, "json": False}
    return SimpleNamespace(**{**base, **over})


def _write(conn, tmp_path, rdrs):
    store.run_due_receipts(
        conn, storage_path=tmp_path / "seo", readers=rdrs, now=NOW,
        story_needed_for=all_stories, visual=fake_visual, sleep=lambda s: None,
    )  # fmt: skip


def test_the_latest_receipt_and_its_json(conn, tmp_path, capsys):
    seed_item(conn, tmp_path)
    _write(conn, tmp_path, readers(instagram={"stories": []}))
    assert cmd_queue(_args(latest=True), _config(tmp_path)) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"PROOF RECEIPT {PROJECT}#0 (day reel) RED")
    assert "RED   instagram" in out and "story NO" in out
    assert cmd_queue(_args(item=f"{PROJECT}#0", json=True), _config(tmp_path)) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "red"


def test_no_receipt_is_said(conn, tmp_path, capsys):
    assert cmd_queue(_args(item="nothing#0"), _config(tmp_path)) == 1
    assert "RECEIPT none" in capsys.readouterr().out
    assert cmd_queue(_args(), _config(tmp_path)) == 2


def test_a_relative_queue_path_is_refused(tmp_path, capsys):
    config = SimpleNamespace(seo=SimpleNamespace(storage_path="relative/seo"))
    assert cmd_queue(_args(latest=True), config) == 1


def test_the_re_check_is_read_only(conn, tmp_path, capsys):
    seed_item(conn, tmp_path)
    conn.close()
    db = tmp_path / "seo" / "social_queue.sqlite3"
    before = db.read_bytes()
    args = SimpleNamespace(queue_action="receipt-check", item=PROJECT, json=False, photo_post=False)
    rc = queue_receipt._cmd_check(
        args, _config(tmp_path), readers=readers(youtube={"caption": "changed"}),
        visual=fake_visual, sleep=lambda s: None,
    )  # fmt: skip
    assert rc == 1
    out = capsys.readouterr().out
    assert "RED   youtube" in out and "caption DRIFT" in out
    assert db.read_bytes() == before
    assert not (tmp_path / "seo" / pr.RECEIPTS_DIRNAME).exists()
    check = open_queue_db(tmp_path / "seo")
    try:
        assert store.stored(check, PROJECT) == [] and store.alerts(check) == []
    finally:
        check.close()


def test_the_re_check_of_a_green_item_exits_0(conn, tmp_path, capsys):
    seed_item(conn, tmp_path)
    args = SimpleNamespace(
        queue_action="receipt-check", item=f"{PROJECT}#0", json=True, photo_post=False
    )
    rc = queue_receipt._cmd_check(
        args, _config(tmp_path), readers=readers(), visual=fake_visual, sleep=lambda s: None
    )
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["written_by"].startswith("queue receipt-check")


@pytest.mark.parametrize("kind", ["day_reel", "photo_post"])
def test_reels_and_photo_posts_both_need_their_facebook_and_instagram_stories(kind):
    from gomoveshift.publishing import meta_surfaces

    defaults = meta_surfaces.parse_surfaces(None)
    assert queue_receipt.story_needs("p", kind, defaults) == {"facebook": True, "instagram": True}
    assert queue_receipt.story_needs("p", "short", defaults) == {}


def test_the_phone_push_names_the_receipt_in_plain_words():
    from gomoveshift.console import notify

    title, body, extras = notify._readable(
        "post_receipt_red", {"project": PROJECT}, f"{PROJECT}#0 instagram: no live story"
    )
    assert title == "Post proof receipt: RED"
    assert "no live story" in body and extras["priority"] == 4


def test_a_red_alert_goes_through_the_notify_outbox(monkeypatch, tmp_path):
    from gomoveshift.console import notify

    calls = []
    monkeypatch.setattr(
        notify, "_deliver", lambda data_dir, bucket, key, send: calls.append((bucket, key)) or True
    )
    alert = {
        "id": 7, "project": PROJECT, "short_index": 0, "day_link": None, "slot_at": None,
        "platforms": ["instagram"], "cause": "story", "reason": "no story",
    }  # fmt: skip
    assert queue_receipt._send(tmp_path)(alert) is True
    assert calls == [("post_receipt", "7")]
