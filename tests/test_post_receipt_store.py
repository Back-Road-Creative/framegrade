"""Where the proof receipts go and when an item is due
(``publishing/post_receipt_store.py``). Every platform is a fake."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from gomoveshift.publishing import post_receipt as pr
from gomoveshift.publishing import post_receipt_store as store
from gomoveshift.publishing.queue import enqueue

from post_receipt_fakes import (
    DAY_LINK,
    NOW,
    PROJECT,
    SLOT,
    all_stories,
    queue_conn,
    fake_visual,
    mark_story,
    readers,
    seed_item,
)


@pytest.fixture
def conn(tmp_path):
    yield from queue_conn(tmp_path)


def run(conn, tmp_path, rdrs, *, now=NOW, sent=None, **kw):
    return store.run_due_receipts(
        conn, storage_path=tmp_path / "seo", readers=rdrs, now=now,
        story_needed_for=kw.pop("story_needed_for", all_stories),
        visual=kw.pop("visual", fake_visual), sleep=lambda s: None,
        send=(lambda alert: sent.append(alert) or True) if sent is not None else None, **kw,
    )  # fmt: skip


def only_receipt(conn):
    (receipt,) = store.stored(conn, f"{PROJECT}#0")
    return receipt


def test_a_green_receipt_is_written_as_json_and_a_summary_and_raises_no_alert(conn, tmp_path):
    seed_item(conn, tmp_path)
    sent = []
    result = run(conn, tmp_path, readers(), sent=sent)
    assert (result.written, result.green, result.red, result.alerts) == (1, 1, 0, 0)
    assert sent == [] and store.alerts(conn) == []
    assert [ln.splitlines()[0] for ln in result.lines] == [
        f"PROOF RECEIPT {PROJECT}#0 (day reel) GREEN"
    ]
    folder = tmp_path / "seo" / pr.RECEIPTS_DIRNAME
    (json_file,) = folder.glob("*.json")
    (text_file,) = folder.glob("*.txt")
    assert json.loads(json_file.read_text())["verdict"] == "green"
    assert text_file.read_text().startswith(f"PROOF RECEIPT {PROJECT}#0 (day reel) GREEN")
    receipt = only_receipt(conn)
    assert receipt["written_by"].startswith("gomoveshift post_receipt (automatic")
    assert receipt["visual"]["path"] == str(folder / (json_file.stem + ".png"))


@pytest.mark.parametrize(
    "platform, over, cause",
    [
        ("instagram", {"stories": []}, "story"),
        ("facebook", {"comment": False}, "first_comment"),
        ("youtube", {"link": None}, "link"),
    ],
)
def test_a_red_receipt_alerts_at_once_in_the_queue_alerts_shape(
    conn, tmp_path, platform, over, cause
):
    seed_item(conn, tmp_path)
    sent = []
    result = run(conn, tmp_path, readers(**{platform: over}), sent=sent)
    assert result.red == 1 and result.alerts == 1
    (alert,) = sent
    assert {"kind", "project", "day_link", "slot_at", "reason", "at"} <= set(alert)
    assert alert["kind"] == "receipt_red" and alert["project"] == PROJECT
    assert alert["day_link"] == DAY_LINK and alert["slot_at"] == SLOT.isoformat()
    assert alert["platforms"] == [platform] and cause in alert["cause"].split(",")
    assert alert["reason"].startswith(f"{PROJECT}#0 {platform}: ")
    assert [a["id"] for a in store.alerts(conn)] == [alert["id"]]
    assert conn.execute("SELECT pushed_at FROM post_receipt_alerts").fetchone()[0]


def test_a_red_item_line_alerts_as_the_item(conn, tmp_path):
    seed_item(conn, tmp_path)

    def no_frames(conn, receipt, rows, *, readers, out_path, kind):
        return {"ok": False, "label": pr.VISUAL_LABEL, "error": "instagram: HTTP 403"}

    sent = []
    run(conn, tmp_path, readers(), visual=no_frames, sent=sent)
    assert [a["platforms"] for a in sent] == [["item"]]


def test_one_receipt_per_item_never_a_second(conn, tmp_path):
    seed_item(conn, tmp_path)
    run(conn, tmp_path, readers())
    assert run(conn, tmp_path, readers(), now=NOW + timedelta(hours=1)).written == 0
    assert len(store.stored(conn, PROJECT)) == 1


def test_the_receipt_never_changes_a_delivery_row(conn, tmp_path):
    seed_item(conn, tmp_path)
    before = [dict(r) for r in conn.execute("SELECT * FROM deliveries ORDER BY id")]
    run(conn, tmp_path, readers(instagram={"fail": 2}, facebook={"link": None}))
    assert [dict(r) for r in conn.execute("SELECT * FROM deliveries ORDER BY id")] == before


def test_a_failing_alert_push_stays_due_and_the_receipt_stands(conn, tmp_path):
    seed_item(conn, tmp_path)
    result = store.run_due_receipts(
        conn, storage_path=tmp_path / "seo", readers=readers(facebook={"link": None}), now=NOW,
        story_needed_for=all_stories, visual=fake_visual, sleep=lambda s: None,
        send=lambda alert: False,
    )  # fmt: skip
    assert result.written == 1 and result.alerts == 1
    assert conn.execute("SELECT pushed_at FROM post_receipt_alerts").fetchone()[0] is None
    sent = []
    store.push_alerts(conn, lambda a: sent.append(a) or True, NOW)
    assert len(sent) == 1


def test_an_item_that_cannot_be_receipted_is_an_error_and_the_rest_go_on(
    conn, tmp_path, monkeypatch
):
    seed_item(conn, tmp_path, project="proj-a", published_at=SLOT)
    seed_item(conn, tmp_path, project="proj-b")

    def store_receipt(conn, receipt, storage_path):
        if receipt["project"] == "proj-a":
            raise OSError("disk full")
        return real(conn, receipt, storage_path)

    real = store.store_receipt
    monkeypatch.setattr(store, "store_receipt", store_receipt)
    result = run(conn, tmp_path, readers(), story_needed_for=lambda p, k: {})
    assert result.written == 1
    assert result.errors == ["receipt proj-a#0: not written (OSError: disk full)"]


def test_alerts_since(conn, tmp_path):
    seed_item(conn, tmp_path)
    run(conn, tmp_path, readers(facebook={"comment": False}))
    at = datetime.fromisoformat(store.alerts(conn)[0]["at"])
    assert len(store.alerts(conn, since=at - timedelta(days=7))) == 1
    assert store.alerts(conn, since=at + timedelta(seconds=1)) == []


def test_stored_latest_and_by_project(conn, tmp_path):
    seed_item(conn, tmp_path)
    run(conn, tmp_path, readers())
    assert store.stored(conn, latest=True)[0]["item"] == f"{PROJECT}#0"
    assert store.stored(conn, PROJECT)[0]["item"] == f"{PROJECT}#0"
    assert store.stored(conn, "nothing#0") == []
    with pytest.raises(ValueError):
        store.stored(conn, f"{PROJECT}#x")


# --- when an item is due -------------------------------------------------------------------


def test_not_due_until_settled_after_the_last_platform_went_live(conn, tmp_path):
    seed_item(conn, tmp_path, published_at=NOW - timedelta(minutes=2))
    assert store.due_items(conn, NOW, story_needed_for=all_stories) == []
    assert store.due_items(conn, NOW + pr.MIN_SETTLE) == [(PROJECT, 0)]


def test_not_due_while_a_first_comment_is_still_to_post_until_the_wait_runs_out(conn, tmp_path):
    ids = seed_item(conn, tmp_path, published_at=NOW - timedelta(minutes=30))
    conn.execute(
        "UPDATE deliveries SET first_comment_posted_at=NULL WHERE id=?", (ids["facebook"],)
    )
    conn.commit()
    assert store.due_items(conn, NOW) == []
    conn.execute(
        "UPDATE deliveries SET first_comment_attempts=? WHERE id=?",
        (pr.FIRST_COMMENT_GIVE_UP, ids["facebook"]),
    )
    conn.commit()
    assert store.due_items(conn, NOW) == [(PROJECT, 0)]


def test_due_whatever_is_outstanding_once_the_wait_runs_out(conn, tmp_path):
    ids = seed_item(conn, tmp_path, published_at=NOW - timedelta(minutes=30))
    conn.execute(
        "UPDATE deliveries SET first_comment_posted_at=NULL WHERE id=?", (ids["facebook"],)
    )
    conn.commit()
    assert store.due_items(conn, NOW + pr.MAX_WAIT) == [(PROJECT, 0)]


def test_not_due_while_a_row_is_still_posting(conn, tmp_path):
    seed_item(conn, tmp_path, platforms=("facebook", "instagram"))
    enqueue(conn, PROJECT, 0, "youtube", "HASH1", scheduled_at=SLOT.isoformat())
    assert store.due_items(conn, NOW) == []


def test_a_story_waits_for_its_mark_or_the_settle_time(conn, tmp_path):
    seed_item(conn, tmp_path, published_at=NOW - timedelta(minutes=20))
    mark_story(conn, "unrelated", "facebook_story", "x")
    assert store.due_items(conn, NOW, story_needed_for=all_stories) == []
    for surface in ("facebook_story", "instagram_story"):
        mark_story(conn, PROJECT, surface, "s")
    assert store.due_items(conn, NOW, story_needed_for=all_stories) == [(PROJECT, 0)]


def test_a_story_with_no_mark_is_read_once_the_settle_time_is_gone(conn, tmp_path):
    seed_item(conn, tmp_path, published_at=NOW - timedelta(minutes=20))
    assert store.due_items(conn, NOW, story_needed_for=all_stories) == []
    later = NOW + pr.STORY_SETTLE
    assert store.due_items(conn, later, story_needed_for=all_stories) == [(PROJECT, 0)]


def test_a_scheduled_platform_is_not_read_before_it_goes_live(conn, tmp_path):
    ids = seed_item(conn, tmp_path)
    conn.execute(
        "UPDATE deliveries SET platform_published_at=? WHERE id=?",
        ((NOW + timedelta(hours=2)).isoformat(), ids["facebook"]),
    )
    conn.commit()
    assert store.due_items(conn, NOW) == []
    assert store.due_items(conn, NOW + timedelta(hours=2, minutes=11)) == [(PROJECT, 0)]


def test_an_item_from_before_the_lookback_is_left_to_the_re_check(conn, tmp_path):
    seed_item(conn, tmp_path, published_at=NOW - pr.LOOKBACK - timedelta(hours=1))
    assert store.due_items(conn, NOW) == []


def test_at_most_a_pass_worth_of_receipts_oldest_first(conn, tmp_path):
    for n in range(3):
        seed_item(conn, tmp_path, project=f"proj-{n}", published_at=NOW - timedelta(minutes=50 - n))
    assert store.due_items(conn, NOW, limit=2) == [("proj-0", 0), ("proj-1", 0)]


def test_a_receipt_from_another_source_does_not_count_for_this_one(conn, tmp_path):
    seed_item(conn, tmp_path)
    run(conn, tmp_path, readers())
    assert store.due_items(conn, NOW, source=pr.SOURCE_PHOTO_SPOOL) == [(PROJECT, 0)]
