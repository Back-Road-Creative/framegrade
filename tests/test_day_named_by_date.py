"""A day shown to people is named by its date, never "Day N" (owner, 2026-12-08)."""

import json
import re
from datetime import datetime
from types import SimpleNamespace

import pytest

from gomoveshift.journal_day import ai, build, preview
from gomoveshift.journal_day.day_date import day_date_label
from gomoveshift.publishing import day_reels

LINK = "https://gomoveshift.com/journeys/ireland-2026-11/#day-10"
DAY_N = re.compile(r"\bDay \d+\b")


def test_the_label_is_short_weekday_day_month_year():
    assert day_date_label("2026-11-25") == "Wed 25 Nov 2026"
    assert day_date_label(datetime(2026, 12, 7, 9, 30)) == "Mon 7 Dec 2026"
    assert day_date_label("") == ""
    assert day_date_label(None) == ""


def _doc(**over):
    doc = {
        "schema": day_reels.REQUEST_SCHEMA,
        "video_file_id": "1-XmsePdmWUzVZ5EVTXZbzet",
        "caption": "Cows on the hill, County Donegal\n\nWords.",
        "recording_date": "2026-11-25",
    }
    doc.update(over)
    return json.dumps(doc)


def test_the_default_title_card_is_the_date():
    request = day_reels.parse_request("r.json", _doc())
    assert day_reels.title_card_text(request, LINK) == "Wed 25 Nov 2026"
    with pytest.raises(ValueError, match="names no day"):
        day_reels.title_card_text(request, "https://gomoveshift.com/journeys/x/")


def test_a_custom_card_may_name_the_date_and_still_the_day_the_owner_typed():
    dated = day_reels.parse_request("r.json", _doc(title_card="Wed 25 Nov 2026 Recap"))
    assert day_reels.title_card_text(dated, LINK) == "Wed 25 Nov 2026 Recap"
    other = day_reels.parse_request("r.json", _doc(title_card="A rainy morning"))
    with pytest.raises(ValueError, match="does not name"):
        day_reels.title_card_text(other, LINK)


def test_the_first_comment_leads_with_the_date():
    got = day_reels.journal_first_comment(("facebook", "youtube"), LINK, "2026-11-25")
    assert got == {
        "facebook": f"Wed 25 Nov 2026 in full: {LINK}",
        "youtube": f"Wed 25 Nov 2026 in full: {LINK}",
    }
    assert not DAY_N.search(got["facebook"])
    assert day_reels.journal_first_comment(("facebook",), LINK, "") == {"facebook": LINK}


def test_the_day_reel_title_leads_with_the_date():
    title = day_reels.day_reel_title(
        day_reels.reel_date_label("2026-11-25"), "County Donegal", "Cows\n\nWords.", "2026-11-25"
    )
    assert title.startswith("Wed 25 Nov 2026") and not DAY_N.search(title)


def test_the_post_captions_first_comment_leads_with_the_date():
    draft = ai.Draft(
        heading="Kilcrohane", paragraphs=[{"text": "We walked.", "photos": []}], place_line="Kilcrohane, County Cork",
        country="Ireland", region="County Cork", social_text="Words.",
    )  # fmt: skip
    caps = build.captions(draft, "ireland-2026-11", 12, when="2026-11-27")
    # No route (no photo places): the date "in full", no link (caption spec).
    comment = caps["facebook"]["first_comment"]
    assert comment == "Fri 27 Nov 2026 in full on gomoveshift.com (Journeys)"
    assert not DAY_N.search(comment)
    assert caps["instagram"]["first_comment"] == "Fri 27 Nov 2026 in full: link in our bio."


def test_the_review_preview_names_the_date_not_the_day_number(tmp_path):
    result = SimpleNamespace(draft=None, errors=[], warnings=[], draft_status="")
    photo = SimpleNamespace(id="a", taken=datetime(2026, 11, 27, 10, 0), path=tmp_path / "a.jpg")
    out = tmp_path / "preview.html"
    preview.write_preview(
        out, result=result, photos=[photo], caps={}, trip="ireland-2026-11", day=12
    )
    page = out.read_text(encoding="utf-8")
    assert "Fri 27 Nov 2026" in page
    assert not DAY_N.search(page)
