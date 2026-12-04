"""The proof receipt's read-back (``publishing/post_receipt_check.py``): each
platform's post read back and checked, field by field. Every platform is a fake."""

from __future__ import annotations

from datetime import timedelta

import pytest

from gomoveshift.publishing import post_receipt as pr
from gomoveshift.publishing.post_receipt_check import build_receipt, render_summary
from gomoveshift.publishing.queue import enqueue, transition

from post_receipt_fakes import (
    CAPTIONS,
    DAY_LINK,
    NOW,
    POST_IDS,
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


def check(conn, tmp_path, rdrs, *, project=PROJECT, sleeps=None, **kw):
    return build_receipt(
        conn, project, 0, readers=rdrs, now=kw.pop("now", NOW),
        story_needed_for=kw.pop("story_needed_for", all_stories),
        visual=kw.pop("visual", fake_visual), visual_path=tmp_path / "proof.png",
        sleep=(sleeps.append if sleeps is not None else (lambda s: None)), **kw,
    )  # fmt: skip


def test_an_all_green_receipt(conn, tmp_path):
    seed_item(conn, tmp_path)
    receipt = check(conn, tmp_path, readers())
    assert receipt["schema"] == pr.SCHEMA_ID
    assert receipt["verdict"] == "green" and receipt["red"] == []
    assert receipt["item"] == f"{PROJECT}#0"
    assert receipt["kind"] == pr.KIND_DAY_REEL
    assert receipt["day_link"] == DAY_LINK
    assert receipt["slot_at"] == SLOT.isoformat()
    for platform in pr.PLATFORMS:
        line = receipt["platforms"][platform]
        assert line["red"] == []
        assert line["link"] == f"https://{platform}.invalid/p/{POST_IDS[platform]}"
        assert line["link_source"] == "read back from the platform API"
        assert line["caption"]["match"] is True
        assert line["late"] is False and line["late_minutes"] == 1.0
    assert receipt["platforms"]["facebook"]["story"]["present"] is True
    assert receipt["platforms"]["instagram"]["story"]["present"] is True
    assert receipt["platforms"]["facebook"]["first_comment"]["present"] is True
    assert receipt["platforms"]["youtube"]["first_comment"]["present"] is True
    assert receipt["platforms"]["instagram"]["first_comment"]["asked"] is False

    summary = render_summary(receipt).splitlines()
    assert summary[0] == f"PROOF RECEIPT {PROJECT}#0 (day reel) GREEN"
    lines = [ln for ln in summary if ln.startswith(("GREEN", "RED"))]
    assert len(lines) == 3 and all(ln.startswith("GREEN") for ln in lines)
    assert any("overlay check, not a platform screenshot" in ln for ln in summary)


def test_the_read_back_writes_nothing(conn, tmp_path):
    seed_item(conn, tmp_path)
    before = [dict(r) for r in conn.execute("SELECT * FROM deliveries ORDER BY id")]
    check(conn, tmp_path, readers(instagram={"fail": 2}, facebook={"link": None}))
    assert [dict(r) for r in conn.execute("SELECT * FROM deliveries ORDER BY id")] == before


def test_youtube_is_read_by_its_video_id(conn, tmp_path):
    seed_item(conn, tmp_path)
    rdrs = readers()
    check(conn, tmp_path, rdrs)
    assert rdrs["youtube"].calls[0] == ("read_post", "yt-video-1", "video")


RED_CASES = {
    "no_link": ("instagram", {"link": None}, "link"),
    "not_live": ("youtube", {"live": False}, "live"),
    "story_missing": ("instagram", {"stories": []}, "story"),
    "comment_missing": ("facebook", {"comment": False}, "first_comment"),
    "caption_drift": ("facebook", {"caption": CAPTIONS["facebook"] + " edited"}, "caption"),
    "title_drift": ("youtube", {"title": "Another title"}, "caption"),
    "late": ("instagram", {"posted_at": SLOT + timedelta(minutes=45)}, "late"),
    "early": ("youtube", {"posted_at": SLOT - timedelta(hours=2)}, "late"),
    "no_post_time": ("facebook", {"posted_at": None}, "posted_at"),
}


@pytest.mark.parametrize("case", sorted(RED_CASES))
def test_each_red_field_turns_that_platform_red(conn, tmp_path, case):
    platform, over, cause = RED_CASES[case]
    seed_item(conn, tmp_path)
    receipt = check(conn, tmp_path, readers(**{platform: over}))
    assert receipt["verdict"] == "red"
    assert cause in {r["cause"] for r in receipt["platforms"][platform]["red"]}
    others = [p for p in pr.PLATFORMS if p != platform]
    assert all(receipt["platforms"][p]["red"] == [] for p in others)
    assert f"RED   {platform}" in render_summary(receipt)


def test_a_late_post_is_flagged_with_its_minutes(conn, tmp_path, monkeypatch):
    monkeypatch.setenv(pr.LATE_ENV, "30")
    seed_item(conn, tmp_path)
    receipt = check(conn, tmp_path, readers(youtube={"posted_at": SLOT + timedelta(minutes=41)}))
    line = receipt["platforms"]["youtube"]
    assert line["late"] is True and line["late_minutes"] == 41.0
    assert "posted 41 min after its slot" in line["red"][0]["reason"]
    assert "(+41 min LATE)" in render_summary(receipt)


def test_a_few_minutes_off_the_slot_is_not_late(conn, tmp_path):
    seed_item(conn, tmp_path)
    receipt = check(conn, tmp_path, readers(facebook={"posted_at": SLOT + timedelta(minutes=9)}))
    assert receipt["platforms"]["facebook"]["late"] is False


def test_a_caption_that_differs_only_in_spacing_matches(conn, tmp_path):
    seed_item(conn, tmp_path)
    spaced = "  " + CAPTIONS["instagram"].replace(" ", "  ") + "\n"
    receipt = check(conn, tmp_path, readers(instagram={"caption": spaced}))
    assert receipt["platforms"]["instagram"]["caption"]["match"] is True


def test_a_platform_that_never_posted_is_red_with_its_error(conn, tmp_path):
    seed_item(conn, tmp_path, platforms=("facebook", "instagram"))
    did = enqueue(conn, PROJECT, 0, "youtube", "HASH1", scheduled_at=SLOT.isoformat())
    transition(conn, did, "queued", "failed_permanent", error_detail="quota refused")
    line = check(conn, tmp_path, readers())["platforms"]["youtube"]
    assert line["red"][0]["cause"] == "not_posted"
    assert "quota refused" in line["red"][0]["reason"]


def test_a_row_closed_by_hand_with_no_post_id_is_red(conn, tmp_path):
    ids = seed_item(conn, tmp_path)
    conn.execute(
        "UPDATE deliveries SET platform_post_id=NULL, permalink='https://facebook.invalid/r/1' "
        "WHERE id=?",
        (ids["facebook"],),
    )
    conn.commit()
    line = check(conn, tmp_path, readers())["platforms"]["facebook"]
    assert line["red"][0]["cause"] == "link"
    assert "https://facebook.invalid/r/1, not read back" in line["red"][0]["reason"]


def test_a_missing_visual_proof_is_red(conn, tmp_path):
    seed_item(conn, tmp_path)

    def no_frames(conn, receipt, rows, *, readers, out_path, kind):
        return {"ok": False, "label": pr.VISUAL_LABEL, "error": "instagram: HTTP 403"}

    receipt = check(conn, tmp_path, readers(), visual=no_frames)
    assert receipt["verdict"] == "red"
    assert receipt["red"][0]["cause"] == "visual"
    assert "RED   item: visual proof missing" in render_summary(receipt)


# --- the read-back failing ----------------------------------------------------------------


def test_a_read_back_that_fails_once_is_retried_after_a_short_delay(conn, tmp_path):
    seed_item(conn, tmp_path)
    sleeps = []
    receipt = check(conn, tmp_path, readers(facebook={"fail": 1}), sleeps=sleeps)
    assert sleeps == [pr.RETRY_DELAY_S]
    assert receipt["verdict"] == "green"


def test_a_read_back_that_fails_twice_is_red_with_its_error(conn, tmp_path):
    seed_item(conn, tmp_path)
    sleeps = []
    receipt = check(conn, tmp_path, readers(instagram={"fail": 2}), sleeps=sleeps)
    line = receipt["platforms"]["instagram"]
    assert sleeps == [pr.RETRY_DELAY_S]
    assert line["red"][0]["cause"] == "readback"
    assert "read-back failed twice: RuntimeError: graph answered 500" in line["readback_error"]


def test_a_refused_token_is_red_at_once_without_a_retry(conn, tmp_path):
    class RefusedError(RuntimeError):
        queue_state = "auth_blocked"

    seed_item(conn, tmp_path)
    sleeps = []
    rdrs = readers(facebook={"fail": 2, "error": RefusedError("token")})
    line = check(conn, tmp_path, rdrs, sleeps=sleeps)["platforms"]["facebook"]
    assert sleeps == []
    assert "access token refused" in line["readback_error"]


def test_a_refused_youtube_grant_is_said_as_such(conn, tmp_path):
    from google.auth.exceptions import RefreshError

    seed_item(conn, tmp_path)
    sleeps = []
    rdrs = readers(youtube={"fail": 2, "error": RefreshError("invalid_grant")})
    line = check(conn, tmp_path, rdrs, sleeps=sleeps)["platforms"]["youtube"]
    assert sleeps == [] and "access token refused" in line["readback_error"]


def test_a_reader_that_blows_up_still_gives_a_red_line(conn, tmp_path):
    seed_item(conn, tmp_path)
    rdrs = readers()
    rdrs["youtube"].first_comment_present = None  # not callable: a bug in a reader
    receipt = check(conn, tmp_path, rdrs)
    assert receipt["platforms"]["youtube"]["red"]


def test_no_reader_for_a_platform_is_red(conn, tmp_path):
    seed_item(conn, tmp_path)
    rdrs = readers()
    del rdrs["instagram"]
    receipt = check(conn, tmp_path, rdrs)
    assert receipt["platforms"]["instagram"]["red"][0]["cause"] == "readback"


# --- stories: reels and photo posts -------------------------------------------------------


def test_a_story_the_item_does_not_need_is_reported_but_not_red(conn, tmp_path):
    seed_item(conn, tmp_path, project="proj")
    receipt = check(
        conn, tmp_path, readers(instagram={"stories": []}), project="proj",
        story_needed_for=lambda p, k: {},
    )  # fmt: skip
    assert receipt["kind"] == pr.KIND_SHORT and receipt["verdict"] == "green"
    story = receipt["platforms"]["instagram"]["story"]
    assert story["asked"] is False and story["present"] is False


def test_a_recorded_story_that_is_gone_is_red(conn, tmp_path):
    seed_item(conn, tmp_path)
    mark_story(conn, PROJECT, "instagram_story", "ig-story-9")
    late_story = [{"id": "someone-else", "created": SLOT + timedelta(minutes=5)}]
    line = check(conn, tmp_path, readers(instagram={"stories": late_story}))["platforms"]
    assert line["instagram"]["story"]["present"] is False
    assert "ig-story-9" in line["instagram"]["story"]["detail"]


def test_metas_own_facebook_card_counts_as_the_story(conn, tmp_path):
    """Even where the pipeline recorded a story of its own that is gone."""
    seed_item(conn, tmp_path)
    mark_story(conn, PROJECT, "facebook_story", "fb-story-ours")
    card = [{"id": "fb-card", "created": SLOT + timedelta(minutes=3), "media_id": ""}]
    story = check(conn, tmp_path, readers(facebook={"stories": card}))["platforms"]["facebook"]
    assert story["story"]["present"] is True
    assert "Meta's own card" in story["story"]["detail"]


def test_a_story_another_item_claims_is_not_this_items(conn, tmp_path):
    seed_item(conn, tmp_path)
    mark_story(conn, "day-reel-other", "instagram_story", "story-1")
    receipt = check(conn, tmp_path, readers())
    assert receipt["platforms"]["instagram"]["story"]["present"] is False


def test_a_story_carrying_the_feed_post_is_the_items(conn, tmp_path):
    seed_item(conn, tmp_path)
    old = [{"id": "s", "created": SLOT - timedelta(days=1), "media_id": POST_IDS["facebook"]}]
    receipt = check(conn, tmp_path, readers(facebook={"stories": old}))
    assert receipt["platforms"]["facebook"]["story"]["present"] is True


def test_a_photo_post_without_its_stories_is_red(conn, tmp_path):
    ids = seed_item(conn, tmp_path, project="photo-day-4", platforms=("facebook", "instagram"))
    for platform, kind in (("facebook", "facebook_page_photo"), ("instagram", "instagram_photo")):
        conn.execute("UPDATE deliveries SET upload_kind=? WHERE id=?", (kind, ids[platform]))
    conn.commit()
    rdrs = readers(facebook={"stories": []}, instagram={"stories": []})
    receipt = check(conn, tmp_path, rdrs, project="photo-day-4")
    assert receipt["kind"] == pr.KIND_PHOTO_POST
    for platform in ("facebook", "instagram"):
        assert "story" in {r["cause"] for r in receipt["platforms"][platform]["red"]}
        assert rdrs[platform].calls[0] == ("read_post", POST_IDS[platform], "photo")
