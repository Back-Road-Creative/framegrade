"""The caption spec (svc-media-bridge ``docs/caption-spec.md``) on the PC path.

``tests/fixtures/caption_spec.json`` is a copy of svc-media-bridge's golden cases: the
phone app's builder passes the same ones, so both paths post the same shape. Refresh
the copy when the spec's cases change there.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gomoveshift.instagram_hashtags import INSTAGRAM_MAX_HASHTAGS, instagram_hashtags_in
from gomoveshift.journal_day import ai, build, captions_inbox, checks

FIXTURE = Path(__file__).parent / "fixtures" / "caption_spec.json"
CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_every_golden_case(case):
    assert build.caption_spec_case(case["input"]) == case["expected"]


def _draft(**over):
    fields = dict(
        heading="Kilcrohane",
        paragraphs=[
            {"text": "Rain at first light.", "photos": ["a"]},
            {"text": "By noon the sun was out. We stopped at the pier.", "photos": ["b"]},
        ],
        place_line="Kilcrohane, Sheep's Head",
        country="Ireland",
        region="Cork",
        more_regions=["Kerry", "Clare", "Galway", "Mayo"],
        area="Sheep's Head",
        social_text="A model-written summary that must never reach a caption.",
    )
    fields.update(over)
    return ai.Draft(**fields)


def test_captions_use_the_website_words_not_social_text():
    caps = build.captions(_draft(), "ireland-2026-11", 12, when="2026-11-27")
    fb, ig = caps["facebook"]["caption"], caps["instagram"]["caption"]
    for text in (fb, ig):
        assert "model-written" not in text
        assert text.startswith("Kilcrohane, Sheep's Head\n\nRain at first light. By noon the sun")
        assert "We stopped" not in text  # sentence 3 never
    assert "\n\nFull story: gomoveshift.com (Journeys)\n\n#Ireland " in fb
    assert ig.endswith("\n\nFull story at the link in our bio.")
    assert "https://" not in fb + ig + caps["facebook"]["first_comment"]


def test_stored_order_is_country_area_regions_and_instagram_keeps_its_first_five():
    draft = _draft()
    stored = build.place_payload(draft)["hashtags"]
    assert stored[:3] == ["#Ireland", "#SheepsHead", "#CountyCork"]
    caps = build.captions(draft, "ireland-2026-11", 12, when="2026-11-27")
    ig = instagram_hashtags_in(caps["instagram"]["caption"])
    assert ig == stored[:INSTAGRAM_MAX_HASHTAGS]
    # Before the spec the PC kept this same set (country, area, then regions in order).
    assert set(ig) == set(
        instagram_hashtags_in(
            build.instagram_hashtags("Ireland", ["Cork", *draft.more_regions], "Sheep's Head")
        )
    )
    assert instagram_hashtags_in(caps["facebook"]["caption"]) == stored


def test_first_comments_carry_the_route_or_the_date_and_never_a_link():
    caps = build.captions(
        _draft(), "ireland-2026-11", 12, when="2026-11-27",
        photo_places=["Kilcrohane", "", "kilcrohane", "Sheep's Head Lighthouse"],
    )  # fmt: skip
    route = "Kilcrohane · Sheep's Head Lighthouse"
    assert caps["facebook"]["first_comment"] == caps["instagram"]["first_comment"] == route
    one = build.captions(
        _draft(), "ireland-2026-11", 12, when="2026-11-27", photo_places=["Kilcrohane"]
    )
    assert (
        one["facebook"]["first_comment"] == "Fri 27 Nov 2026 in full on gomoveshift.com (Journeys)"
    )
    assert one["instagram"]["first_comment"] == "Fri 27 Nov 2026 in full: link in our bio."


def test_a_day_without_a_place_line_leads_with_the_heading():
    caps = build.captions(_draft(place_line=""), "ireland-2026-11", 12, when="2026-11-27")
    assert caps["facebook"]["caption"].startswith("Kilcrohane\n\nRain at first light.")


def test_the_walk_paragraph_counts_as_website_text():
    draft = _draft(paragraphs=[{"text": "", "photos": ["a"]}])

    class Walk:
        def sentence(self):
            return "We walked 2 km from the pier."

    caps = build.captions(draft, "ireland-2026-11", 12, walks=[Walk()])
    assert "\n\nWe walked 2 km from the pier.\n\n" in caps["facebook"]["caption"]


def test_the_caption_check_takes_the_instagram_closing_line():
    caps = build.captions(_draft(), "ireland-2026-11", 12, when="2026-11-27")
    for key, last in (("facebook", ""), ("instagram", build.INSTAGRAM_BIO_LINE)):
        assert checks.caption_problems(caps[key]["caption"], "Kilcrohane", "Ireland", last) == []
    # A tag line moved below the closing line, or no closing line, is refused.
    bad = "Kilcrohane\n\nWords.\n\nFull story at the link in our bio.\n\n#Ireland"
    assert checks.caption_problems(bad, "Kilcrohane", "Ireland", build.INSTAGRAM_BIO_LINE)
    long = "Kilcrohane\n\n" + "x" * 2200 + "\n\n#Ireland\n\n" + build.INSTAGRAM_BIO_LINE
    assert any(
        "over the 2200" in p
        for p in checks.caption_problems(
            long, "Kilcrohane", "Ireland", build.INSTAGRAM_BIO_LINE, 2200
        )
    )


def test_the_inbox_entry_carries_the_instagram_first_comment():
    caps = build.captions(
        _draft(), "ireland-2026-11", 12, when="2026-11-27", photo_places=["A town", "B town"]
    )
    doc = captions_inbox.entry(caps, "ireland-2026-11", 12, caps["journal_url"])
    assert doc["instagram"]["first_comment"] == "A town · B town"
    assert doc["facebook"]["first_comment"] == "A town · B town"
    older = {**caps, "instagram": {"caption": caps["instagram"]["caption"]}}
    assert (
        "first_comment"
        not in captions_inbox.entry(older, "ireland-2026-11", 12, caps["journal_url"])["instagram"]
    )


def test_the_site_name_is_the_bare_host():
    assert build.site_name("https://WWW.GoMoveShift.com/journeys/") == "gomoveshift.com"
    assert build.site_name(build.SITE) == "gomoveshift.com"


def test_social_text_blocks_nothing_but_the_published_words_still_do():
    from types import SimpleNamespace

    photo = SimpleNamespace(id="a", faces=0, portrait=False, place=None, taken=None)
    notes = "Rain at first light at Kilcrohane."
    draft = _draft(
        paragraphs=[{"text": "Rain at first light.", "photos": ["a"]}],
        social_text="A breathtaking 40 km drive past Bantry.",
    )
    errors, _ = checks.check(draft, [photo], notes, places="Kilcrohane Sheep's Head Ireland")
    assert not [e for e in errors if "40" in e or "Bantry" in e or "breathtaking" in e], errors
    draft.paragraphs[0]["text"] = "A breathtaking 40 km drive past Bantry."
    errors, _ = checks.check(draft, [photo], notes, places="Kilcrohane Sheep's Head Ireland")
    assert any("40" in e for e in errors) and any("Bantry" in e for e in errors), errors
    assert any("breathtaking" in e for e in errors), errors


def test_a_day_with_no_date_says_in_full_alone():
    # The case proposed for the shared fixture: an empty ``start`` means no date.
    got = build.caption_spec_case(
        {
            "heading": "Glenties to Portnoo",
            "place": {"line": "", "hashtags": ["#Ireland", "#Donegal"]},
            "text": "Rain at first light.\n[photo 1]\nWe stopped at Narin.",
            "photos": [{"key": "0000000000000001", "place": "Portnoo"}],
            "start": "",
            "n": 3,
            "origin": "https://gomoveshift.com",
        }
    )
    assert got == {
        "facebook": "Glenties to Portnoo\n\nRain at first light. We stopped at Narin.\n\n"
        "Full story: gomoveshift.com (Journeys)\n\n#Ireland #Donegal",
        "instagram": "Glenties to Portnoo\n\nRain at first light. We stopped at Narin.\n\n"
        "#Ireland #Donegal\n\nFull story at the link in our bio.",
        "fbComment": "In full on gomoveshift.com (Journeys)",
        "igComment": "In full: link in our bio.",
    }
