"""What the proof receipt takes from the queue (``publishing/post_receipt.py``): which
row counts, the post id to read, what was approved and the day the item links."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from gomoveshift.publishing import post_receipt as pr
from gomoveshift.publishing.queue import enqueue, transition

from post_receipt_fakes import (
    CAPTIONS,
    DAY_LINK,
    PROJECT,
    SLOT,
    TITLE,
    _record,
    queue_conn,
    row_of,
    seed_item,
)


@pytest.fixture
def conn(tmp_path):
    yield from queue_conn(tmp_path)


def test_the_approved_words_come_from_the_publish_record(conn, tmp_path):
    seed_item(conn, tmp_path)
    for platform in ("facebook", "instagram"):
        approved, source = pr.approved_text(conn, row_of(conn, platform))
        assert approved == {"caption": CAPTIONS[platform]} and source == "publish record"
    approved, source = pr.approved_text(conn, row_of(conn, "youtube"))
    assert approved == {"caption": CAPTIONS["youtube"], "title": TITLE}
    assert source == "publish record"


def test_a_photo_posts_approved_caption_is_its_signed_request(conn, tmp_path):
    ids = seed_item(conn, tmp_path, platforms=("facebook",))
    conn.execute(
        "INSERT INTO facebook_photo_attempts (delivery_id, plan_sha256, item_index, "
        "request_json, write_started_at) VALUES (?,?,?,?,?)",
        (ids["facebook"], "p" * 64, 0, json.dumps({"caption": "Signed words"}), SLOT.isoformat()),
    )
    conn.commit()
    approved, source = pr.approved_text(conn, row_of(conn, "facebook"))
    assert approved == {"caption": "Signed words"}
    assert source == "signed request (facebook_photo_attempts)"


def test_no_publish_record_means_the_approved_caption_is_unknown(conn, tmp_path):
    seed_item(conn, tmp_path, platforms=("instagram",))
    conn.execute("UPDATE deliveries SET sidecar_path=NULL")
    conn.commit()
    approved, why = pr.approved_text(conn, row_of(conn, "instagram"))
    assert approved is None and why.startswith("approved caption unknown")


def test_youtube_is_matched_against_the_reviewed_description_it_was_sent(monkeypatch, tmp_path):
    """``youtube_adapter.publish`` sends the Waypost-reviewed description, not the
    publish record's own, when the Short has clip places."""
    from gomoveshift.publishing import youtube_adapter

    record = _record(tmp_path, sampled_regions=("a",))
    surfaces = {"description.short": "Reviewed words."}
    monkeypatch.setattr(
        youtube_adapter, "build_short_final_text_review", lambda r: {"surfaces": surfaces}
    )
    monkeypatch.setattr(
        "seo_manager.analytics.final_text_surfaces.compose_description",
        lambda s: "composed: " + s["description.short"],
    )
    assert pr._youtube_description_sent(record) == (
        "composed: Reviewed words.",
        "final-text review (as sent)",
    )

    def broken(r):
        raise RuntimeError("no route record")

    monkeypatch.setattr(youtube_adapter, "build_short_final_text_review", broken)
    text, source = pr._youtube_description_sent(record)
    assert text == CAPTIONS["youtube"]
    assert "could not be rebuilt: RuntimeError: no route record" in source
    assert pr._youtube_description_sent(_record(tmp_path)) == (
        CAPTIONS["youtube"],
        "publish record",
    )


def test_the_post_id_read_is_the_one_each_platform_answers_to(conn, tmp_path):
    ids = seed_item(conn, tmp_path)
    assert pr.object_id(conn, row_of(conn, "youtube")) == "yt-video-1"  # not its playlist
    assert pr.object_id(conn, row_of(conn, "facebook")) == "fb-video-1"
    from gomoveshift.publishing.instagram_photo_delivery import init_instagram_photo_ledger

    init_instagram_photo_ledger(conn)
    conn.execute(
        "INSERT INTO instagram_photo_attempts (delivery_id, plan_sha256, request_json, "
        "started_at, media_id) VALUES (?, ?, '{}', ?, ?)",
        (ids["instagram"], "p" * 64, SLOT.isoformat(), "ig-photo-media"),
    )
    conn.execute(
        "UPDATE deliveries SET upload_kind='instagram_photo', "
        "platform_post_id='https://instagram.invalid/p/x' WHERE id=?",
        (ids["instagram"],),
    )
    conn.commit()
    assert pr.object_id(conn, row_of(conn, "instagram")) == "ig-photo-media"


def test_the_day_link_is_the_journal_day_the_item_names(conn, tmp_path):
    seed_item(conn, tmp_path)
    rows = pr._latest_per_platform(pr._rows(conn, PROJECT, 0))
    assert pr.day_link_of(conn, rows) == DAY_LINK


@pytest.mark.parametrize(
    "upload_kind, expected", [("facebook_page_photo", "photo"), ("instagram_carousel", "photo")]
)
def test_a_photo_delivery_is_a_photo_post(conn, tmp_path, upload_kind, expected):
    ids = seed_item(conn, tmp_path, project="photos-day-4", platforms=("facebook",))
    conn.execute("UPDATE deliveries SET upload_kind=? WHERE id=?", (upload_kind, ids["facebook"]))
    conn.commit()
    row = row_of(conn, "facebook")
    assert pr.post_kind(row) == expected
    assert pr.kind_of("photos-day-4", pr.SOURCE_QUEUE, [row]) == pr.KIND_PHOTO_POST


def test_kinds_of_item():
    assert pr.kind_of(PROJECT, pr.SOURCE_QUEUE, []) == pr.KIND_DAY_REEL
    assert pr.kind_of("proj", pr.SOURCE_PHOTO_SPOOL, []) == pr.KIND_PHOTO_POST
    assert pr.kind_of("proj", pr.SOURCE_QUEUE, []) == pr.KIND_SHORT


def test_the_published_row_counts_over_a_failed_retry(conn, tmp_path):
    seed_item(conn, tmp_path, platforms=("facebook",))
    did = enqueue(conn, PROJECT, 0, "facebook", "HASH1", scheduled_at=SLOT.isoformat())
    transition(conn, did, "queued", "failed_permanent", error_detail="duplicate refused")
    rows = pr._latest_per_platform(pr._rows(conn, PROJECT, 0))
    assert rows["facebook"]["status"] == "published"


def test_late_is_the_missed_slot_setting(monkeypatch):
    monkeypatch.delenv(pr.LATE_ENV, raising=False)
    assert pr.late_after() == timedelta(minutes=pr.DEFAULT_LATE_MIN)
    monkeypatch.setenv(pr.LATE_ENV, "12")
    assert pr.late_after() == timedelta(minutes=12)
    monkeypatch.setenv(pr.LATE_ENV, "soon")
    assert pr.late_after() == timedelta(minutes=pr.DEFAULT_LATE_MIN)
