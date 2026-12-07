"""A reel is never titled, or opened, with a place alone (owner, 2026-12-06: the cow reel
went out on YouTube as "County Donegal").

Boundaries of ``reel_title.lead_problem``, where its feature comes from, the holds on every
platform (YouTube, Facebook, Instagram) at enqueue, at the drain and in the media bridge's
consumers, and a source gate: every reel title builder and upload client calls the check.
"""

from __future__ import annotations

import ast
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from gomoveshift import reel_title as rt

ROOT = Path(__file__).resolve().parents[1] / "gomoveshift"


# --- the check ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title, places",
    [
        ("County Donegal", ()),
        ("Donegal, Ireland", ()),
        ("Donegal, Ireland", ("County Donegal",)),
        ("County Donegal, Ireland #Donegal", ()),
        ("GoMoveShift: County Donegal", ()),
        ("Ireland in 4K", ()),
        ("\U0001f4cd Wythe County.", ()),
        ("Colleton County, SC", ("Colleton County, SC",)),
        ("Glenties", ("Glenties, County Donegal",)),
        ("Sep 19, 5th stretch: County Cork", ()),
        ("County Kerry and County Cork", ()),
    ],
)
def test_a_title_that_is_only_a_place_is_refused(title, places):
    problem = rt.lead_problem(title, places)
    assert problem and "names only a place" in problem


@pytest.mark.parametrize(
    "title, places",
    [
        ("Cows on a Donegal hill farm", ("County Donegal",)),
        ("Cows on a Donegal hill farm", ()),
        ("Assaranca Waterfall, County Donegal", ()),
        ("Day 21: Assaranca Waterfall and the path up, County Donegal", ()),
        ("Coastal roads, County Cork", ("County Cork",)),
        ("Walking down the glen", ()),
        ("Sep 19, 5th stretch: Coastal roads, County Cork", ("County Cork",)),
    ],
)
def test_a_title_that_names_what_the_reel_shows_passes(title, places):
    assert rt.lead_problem(title, places) is None


def test_a_lead_naming_no_place_is_not_this_checks_to_judge():
    assert rt.lead_problem("x") is None
    assert rt.lead_problem("") is None


def test_the_caption_lead_is_its_first_line_of_words():
    caption = "#Donegal\nCounty Donegal\n\nThe cows came down to see me off."
    assert rt.caption_lead(caption) == "County Donegal"
    assert "Facebook first line" in rt.caption_lead_problem(caption, where="Facebook first line")
    assert rt.caption_lead_problem("Cows at the gate, County Donegal\n\n#Ireland") is None


def test_no_place_or_feature_list_lives_in_the_check():
    """The place words come from the post and the tables the code already had
    (``journal_day.regions``, ``content_gates``): no literal collection in the check holds
    a place or a feature name (its word sets are lower-case grammar and stamp words)."""
    tree = ast.parse((ROOT / "reel_title.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        strings = [e for e in getattr(node, "elts", []) if isinstance(e, ast.Constant)]
        if isinstance(node, (ast.Set, ast.List, ast.Tuple)) and len(strings) >= 3:
            for elt in node.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    assert elt.value == elt.value.lower(), elt.value


# --- the feature ----------------------------------------------------------------------


def _gps(name, km, kind="waterfall"):
    return {"name": name, "kind": kind, "distance_km": km}


def test_a_feature_from_the_notes_beats_the_gps_and_the_scene():
    found = rt.choose_feature(
        notes=["Cows on a hill farm"],
        gps=[_gps("Assaranca Waterfall", 0.2)],
        scene=["A stone wall"],
        places=["County Donegal"],
    )
    assert found == rt.Feature("Cows on a hill farm", "notes")


def test_a_gps_feature_counts_only_within_the_radius():
    near = rt.choose_feature(gps=[_gps("Far Falls", 3.0), _gps("Near Falls", 0.3)])
    assert near is not None and near.text == "Near Falls" and near.source == "gps"
    assert rt.choose_feature(gps=[_gps("Far Falls", rt.GPS_FEATURE_RADIUS_KM + 0.01)]) is None
    assert rt.choose_feature(gps=[{"name": "No Distance Falls", "kind": "waterfall"}]) is None
    assert rt.choose_feature(gps=[_gps("Some Town", 0.1, kind="town")]) is None


def test_the_scene_description_is_the_last_source_and_is_trimmed():
    found = rt.choose_feature(
        scene=["cows grazing on a green hillside beside a stone wall and a gate"]
    )
    assert found is not None and found.source == "scene"
    assert found.text.startswith("Cows grazing") and not found.text.endswith(" a")
    assert len(found.text) <= rt.SCENE_FEATURE_MAX_CHARS


def test_no_feature_anywhere_gives_none():
    assert rt.choose_feature(notes=["", "County Donegal"], scene=["Ireland"]) is None


def test_the_lead_puts_the_feature_first():
    assert rt.feature_lead("Assaranca Waterfall", "County Donegal") == (
        "Assaranca Waterfall, County Donegal"
    )
    assert rt.feature_lead("Cows on a County Donegal farm", "County Donegal") == (
        "Cows on a County Donegal farm"
    )


def test_a_model_feature_must_be_in_the_notes():
    notes = "We walked up past the waterfall and the cows on the hill farm."
    assert rt.notes_name("cows on a hill farm", notes)
    assert not rt.notes_name("a lighthouse", notes)


# --- the journal day: the place line leads with the feature ----------------------------


def _draft(**kw):
    from gomoveshift.journal_day import ai

    base = dict(heading="Day 21", paragraphs=[{"text": "t", "photos": ["P1"]}],
                place_line="County Donegal", country="Ireland", region="Donegal")  # fmt: skip
    return ai.Draft(**{**base, **kw})


def test_the_journal_day_takes_the_feature_from_the_notes_first():
    from gomoveshift.journal_day import build

    draft = _draft(alts={"P1": "A stone wall"})
    notes, errors = build._lead_with_feature(
        draft, [], "notes", "", {"feature": "Assaranca Waterfall"}, True,
        features_fn=lambda pts: [_gps("Other Falls", 0.1)],
    )  # fmt: skip
    assert errors == [] and draft.place_line == "Assaranca Waterfall, County Donegal"
    assert "from the notes" in notes[0]


def test_the_journal_day_takes_a_gps_feature_then_the_scene():
    from gomoveshift.journal_day import build

    photo = SimpleNamespace(id="P1", gps=(54.8, -8.4))
    draft = _draft(alts={"P1": "Cows grazing by a gate"})
    build._lead_with_feature(
        draft, [photo], "", "", {}, True, features_fn=lambda pts: [_gps("Near Falls", 0.2)]
    )
    assert draft.place_line == "Near Falls, County Donegal"
    draft = _draft(alts={"P1": "Cows grazing by a gate"})
    build._lead_with_feature(draft, [photo], "", "", {}, True, features_fn=lambda pts: [])
    assert draft.place_line == "Cows grazing by a gate, County Donegal"


def test_a_model_feature_not_in_the_notes_is_not_used():
    from gomoveshift.journal_day import build

    draft = _draft(feature="a lighthouse")
    notes, errors = build._lead_with_feature(
        draft, [], "We saw cows.", "", {}, True, features_fn=lambda pts: []
    )
    assert errors and "no feature was found" in errors[0]
    assert draft.place_line == "County Donegal"


def test_a_reel_day_with_no_feature_is_blocked_a_photo_day_is_warned():
    from gomoveshift.journal_day import build

    _, errors = build._lead_with_feature(_draft(), [], "", "", {}, True, features_fn=lambda p: [])
    assert errors and errors[0].startswith("reel title:")
    warned, errors = build._lead_with_feature(
        _draft(), [], "", "", {}, False, features_fn=lambda p: []
    )
    assert errors == [] and warned[0].startswith("lead line:")


def test_a_place_line_from_the_notes_that_names_more_than_a_place_stands():
    from gomoveshift.journal_day import build

    draft = _draft(place_line="Dooneen and the Reen headland, Sheep's Head")
    assert build._lead_with_feature(draft, [], "", "", {}, True) == ([], [])
    assert draft.place_line == "Dooneen and the Reen headland, Sheep's Head"


# --- the day reel request: refused at the hand-over -------------------------------------


def _request(caption, **extra):
    doc = {"schema": "gms.day_reel_request/v1", "video_file_id": "abcdefghijklmnopqrstu",
           "caption": caption, "recording_date": "2026-12-05",
           "journal_url": "https://gomoveshift.com/journal/ireland-2026/#day-21", **extra}  # fmt: skip
    return json.dumps(doc)


def test_a_day_reel_request_whose_caption_opens_with_a_place_alone_is_refused():
    from gomoveshift.publishing import day_reels

    with pytest.raises(ValueError, match="names only a place"):
        day_reels.parse_request(
            "r.json", _request("County Donegal\n\nCows.", place="County Donegal")
        )
    ok = day_reels.parse_request(
        "r.json", _request("Cows at the gate, County Donegal\n\nThey came down.")
    )
    assert ok.caption.startswith("Cows")
    # the day's sights lead the caption as it is sent, so they are the feature
    led = day_reels.parse_request(
        "r.json",
        _request("County Donegal\n\nCows.", place="County Donegal", sights="Assaranca Waterfall"),
    )
    assert led.sights == "Assaranca Waterfall"


# --- the queue: refused at enqueue, held at the drain ---------------------------------


def _raw_record(title, *, fb="Passing through County Cork.", ig="County Cork, POV", fmt="short"):
    return {
        "format": fmt,
        "media": {"width": 1080, "height": 1920, "duration_seconds": 30.0},
        "sampled_regions": ["County Cork"],
        "payloads": {
            "youtube": {"title": title, "description": "POV Pt.1: driving through County Cork"},
            "facebook": {"description": fb},
            "instagram": {"caption": ig},
        },
    }


def test_a_queued_reel_is_judged_on_youtube_facebook_and_instagram():
    assert "YouTube title" in rt.record_problem(_raw_record("County Cork"))
    assert "Facebook" in rt.record_problem(
        _raw_record("Coastal roads, County Cork", fb="County Cork")
    )
    assert "Instagram" in rt.record_problem(
        _raw_record("Coastal roads, County Cork", ig="\U0001f4cd County Cork\n\n#Cork")
    )
    assert rt.record_problem(_raw_record("Coastal roads, County Cork")) is None


def test_a_long_form_or_a_photo_is_not_judged_as_a_reel():
    assert rt.record_problem(_raw_record("County Kerry to County Cork", fmt="long_form")) is None
    assert rt.record_problem(_raw_record("County Cork", fmt="photo")) is None
    landscape = _raw_record("County Cork", fmt=None)
    landscape["media"].update(width=1920, height=1080)
    assert rt.record_problem(landscape) is None
    day_reel = _raw_record("County Cork", fmt=None)
    assert rt.record_problem(day_reel)  # a day reel's sidecar states no format


def test_the_drain_holds_a_queued_reel_titled_with_a_place_alone():
    from gomoveshift.publishing import place_label_gate

    record = SimpleNamespace(
        format="short", media=SimpleNamespace(width=1080, height=1920, duration_seconds=20.0),
        sampled_regions=("County Donegal",), bracket_route=None, route_record=None,
        payloads=SimpleNamespace(
            youtube=SimpleNamespace(title="County Donegal", description="Cows."),
            facebook=None, instagram=None,
        ),
    )  # fmt: skip
    problem = place_label_gate.reel_title_problem(record)
    assert problem and "names only a place" in problem and "sync-short-text" in problem


def test_enqueue_refuses_the_reel_and_says_why():
    source = (ROOT / "publishing" / "enqueue_from_plan.py").read_text(encoding="utf-8")
    assert "reel_title.record_problem(record)" in source
    assert "kind=reel_title.REEL_TITLE_REFUSED_KIND" in source


# --- the media bridge's consumers -----------------------------------------------------


def test_the_bridge_youtube_short_is_not_sent_with_a_place_title():
    from gomoveshift.publishing import youtube_short_delivery as ysd

    with pytest.raises(ValueError, match="names only a place"):
        ysd.short_text("County Donegal\n\n#Ireland", "2026-12-05")
    text = ysd.short_text("Cows on a Donegal hill farm\n\n#Ireland", "2026-12-05")
    assert text.title == "Cows on a Donegal hill farm"


def test_the_bridge_facebook_reel_is_held_before_any_write(tmp_path, monkeypatch):
    from gomoveshift.publishing import facebook_reel_delivery as frd

    held = []
    monkeypatch.setattr(rt, "record_hold_incident", lambda *a: held.append(a))
    conn = sqlite3.connect(":memory:", isolation_level=None)
    frd.init_reel_ledger(conn)
    calls = []

    class Client:
        account_id = "123"

        def start_upload(self):
            calls.append("start")
            raise AssertionError("nothing may be sent")

    now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
    video = b"v"
    import hashlib

    proof = frd.AuthorizedReel(
        delivery_id=7, plan_sha256="a" * 64, receipt_sha256="b" * 64, nonce="c" * 64,
        item_index=0, page_id="123", caption="County Donegal\n\n#Ireland",
        media_sha256=hashlib.sha256(video).hexdigest(), video_bytes=video,
        not_before=now - timedelta(minutes=1), not_after=now + timedelta(minutes=10),
        valid_until=now + timedelta(minutes=5), kind="VIDEO", audience="public",
        media_purpose="publication_master",
    )  # fmt: skip
    delivery = frd.FacebookReelDelivery(
        conn, Client(), authorize=lambda i: proof, clock=lambda: now
    )
    with pytest.raises(frd.ReelTitleRefusedError, match="names only a place"):
        delivery.deliver(7)
    assert calls == [] and held and held[0][0] == "facebook"
    assert conn.execute("SELECT COUNT(*) FROM facebook_reel_attempts").fetchone()[0] == 0


# --- the drive Short's title -------------------------------------------------------------


def _generator(terrain):
    from gomoveshift.pipeline.social_generator import SocialGenerator

    return SocialGenerator(
        location="County Cork, Ireland", project_name="cork_01", recording_date="Sep 2025",
        series_part=1, county="County Cork", terrain_type=terrain,
    )  # fmt: skip


def test_a_drive_short_title_leads_with_its_classified_terrain(monkeypatch):
    from gomoveshift.pipeline import longform_metadata
    from gomoveshift.pipeline.social_generator import TitleFacts

    monkeypatch.setattr(longform_metadata, "load_published_titles", lambda: set())
    gen = _generator("coastal")
    monkeypatch.setattr(gen, "_spooled_opener_keys", lambda: {})
    facts = TitleFacts(date="2025-09-19", ordinal=5, secs=38, place_ok=True)
    title = gen._compose_stamped_title(facts, "yt", 100, place="County Cork")
    assert title == "Coastal roads, County Cork"
    assert rt.lead_problem(title, ["County Cork"]) is None


def test_a_drive_short_with_no_terrain_leads_with_the_drive(monkeypatch):
    # "Sep 19, 5th stretch: County Cork" (coordinator, 2026-12-06): with no terrain the
    # footage is still a drive, so the title says so before the place.
    from gomoveshift.pipeline import longform_metadata
    from gomoveshift.pipeline.social_generator import TitleFacts

    monkeypatch.setattr(longform_metadata, "load_published_titles", lambda: set())
    gen = _generator("countryside")
    monkeypatch.setattr(gen, "_spooled_opener_keys", lambda: {})
    facts = TitleFacts(date="2025-09-19", ordinal=5, secs=38, place_ok=True)
    title = gen._compose_stamped_title(facts, "yt", 100, place="County Cork")
    assert title == "Driving through County Cork"
    assert rt.lead_problem(title, ["County Cork"]) is None
    # a place already used falls back to the stamp, which keeps the lead
    gen._used_titles["yt"] = {"driving through county cork"}
    stamped = gen._compose_stamped_title(facts, "yt", 100, place="County Cork")
    assert stamped.startswith("Sep 19, 5th stretch: ") and "Driving through County Cork" in stamped
    assert rt.lead_problem(stamped, ["County Cork"]) is None


def test_the_final_text_review_backs_only_the_generators_own_lead():
    from gomoveshift.publishing.short_title_review import short_title_filler

    regions = ["County Cork"]
    assert {"driving", "through"} <= set(
        short_title_filler("Driving through County Cork", "2025-09-19", regions)
    )
    stamped = "Sep 19, 5th stretch: 38 seconds, Driving through County Cork"
    assert {"driving", "through"} <= set(short_title_filler(stamped, "2025-09-19", regions))
    assert {"coastal", "roads"} <= set(
        short_title_filler("Coastal roads, County Cork", "2025-09-19", regions)
    )
    # any other lead stays a name nothing backs, so the review refuses it
    for title in ("Waterfall, County Cork", "County Cork, driving through"):
        assert not {"waterfall", "driving"} & set(
            short_title_filler(title, "2025-09-19", regions)
        ), title


def test_no_caption_opener_is_the_place_alone():
    from gomoveshift.pipeline import social_generator as sg

    for pool in (sg.YOUTUBE_CAPTION_TEMPLATES, sg.FACEBOOK_CAPTION_TEMPLATES,
                 sg.INSTAGRAM_CAPTION_TEMPLATES):  # fmt: skip
        for template in pool:
            line = template.format(location="County Cork")
            assert rt.lead_problem(line, ["County Cork"]) is None, template


# --- the source gate: every reel title builder and upload client calls the check -------

#: Every module that builds a reel or Short title, or the first line of its words, or
#: uploads one, and the ``reel_title`` call it must make. A new builder joins this list.
REEL_TITLE_SURFACES = {
    "journal_day/build.py": "rt.lead_problem",
    "pipeline/social_generator.py": "lead_problem(",
    "publishing/day_reels.py": "caption_lead_problem(",
    "publishing/enqueue_from_plan.py": "reel_title.record_problem(",
    "publishing/place_label_gate.py": "record_problem(",
    "publishing/youtube_short_delivery.py": "post_problem(",
    "publishing/facebook_reel_delivery.py": "reel_title.caption_lead_problem(",
    "publishing/instagram_reel_delivery.py": "reel_title.caption_lead_problem(",
}


@pytest.mark.parametrize("module, call", sorted(REEL_TITLE_SURFACES.items()))
def test_every_reel_title_surface_calls_the_shared_check(module, call):
    source = (ROOT / module).read_text(encoding="utf-8")
    assert call in source, f"{module} builds or uploads reel text without {call}"


def _calls_youtube_title(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            if name in ("youtube_title", "day_reel_title", "short_text"):
                return True
    return False


def test_no_unlisted_module_builds_a_reel_title():
    """A module that calls a reel title builder (``day_reels.youtube_title``,
    ``day_reel_title``, ``youtube_short_delivery.short_text``) is a reel title surface:
    it is listed above, so its text goes through ``reel_title``."""
    found = {
        str(p.relative_to(ROOT))
        for p in ROOT.rglob("*.py")
        if "__pycache__" not in p.parts and _calls_youtube_title(p)
    }
    unlisted = found - set(REEL_TITLE_SURFACES) - {"publishing/day_reel_text_check.py"}
    assert not unlisted, f"reel title built outside the shared check: {sorted(unlisted)}"


def test_the_surface_list_names_real_files():
    for module in REEL_TITLE_SURFACES:
        assert (ROOT / module).is_file(), module
    assert re.search(r"def lead_problem\(", (ROOT / "reel_title.py").read_text(encoding="utf-8"))


# --- each row is judged on the text it posts ------------------------------------------
# 2026-12-07: Instagram row 313 (#18) was held at its 10:00 slot because the reel's
# YouTube title, live since Dec 2, named only a place. Its own caption named the road.
# A live post's text can't be rewritten, so a hold on it never clears.


def test_a_row_is_judged_only_on_the_text_its_platform_posts():
    record = _raw_record(
        "County Cork", fb="Coastal roads through County Cork", ig="Coastal roads, County Cork"
    )
    assert rt.record_problem(record, platform="instagram") is None
    assert rt.record_problem(record, platform="facebook") is None
    assert "YouTube title" in rt.record_problem(record, platform="youtube")
    assert "YouTube title" in rt.record_problem(record)  # enqueue still judges every text
    assert "Instagram" in rt.record_problem(
        _raw_record("Coastal roads, County Cork", ig="County Cork"), platform="instagram"
    )
    assert rt.record_problem(record, platform="tiktok")  # no text of its own judged yet


def test_the_drain_holds_only_the_row_whose_own_text_is_a_place_alone(monkeypatch):
    from gomoveshift.publishing import place_label_gate

    monkeypatch.setattr(place_label_gate, "place_label_problem", lambda _r: None)

    record = SimpleNamespace(
        format="short", media=SimpleNamespace(width=1080, height=1920, duration_seconds=20.0,
                                              path="/x/clip.mp4"),
        sampled_regions=("County Donegal",), bracket_route=None, route_record=None,
        payloads=SimpleNamespace(
            youtube=SimpleNamespace(title="County Donegal", description="Cows on the road."),
            facebook=None,
            instagram=SimpleNamespace(caption="Cows on the road, County Donegal"),
        ),
    )  # fmt: skip
    check = place_label_gate.row_place_label_check(lambda p, i: record, full=False)
    row = {"id": 1, "project_name": "p", "short_index": 0, "sidecar_path": "s"}
    assert check({**row, "platform": "instagram"}) is None
    assert "names only a place" in check({**row, "id": 2, "platform": "youtube"})
