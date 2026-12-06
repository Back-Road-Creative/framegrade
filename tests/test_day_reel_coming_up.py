"""A day reel's title and its coming-up line (owner, 2026-12-06): the title is never a
bare county; the day's sights are named up front and lead the title and descriptions."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from gomoveshift.publishing import day_reels
from gomoveshift.publishing.reel_sights import sights_place_problems

SIGHTS = "Assaranca Waterfall and Granny's Pass"
FRAMES = [(1080, 1920), (720, 1280)]


@pytest.mark.parametrize("frame", FRAMES)
def test_the_sights_go_under_the_card_split_at_a_word_never_shrunk(frame):
    size, lines = day_reels.coming_up_lines(SIGHTS, frame, span=700 * frame[0] // 1080)
    assert lines[0] == day_reels.COMING_UP_PREFIX
    assert " ".join(lines[1:]) == SIGHTS, "every word, none cut"
    assert size == day_reels._COMING_UP_FONT_SIZE


def test_short_sights_stay_on_one_line():
    size, lines = day_reels.coming_up_lines("Glengesh Pass")
    assert lines == ("Coming up: Glengesh Pass",)
    assert size == day_reels._COMING_UP_FONT_SIZE


def test_unreadable_sights_are_refused_not_shrunk():
    with pytest.raises(ValueError, match="too long to read"):
        day_reels.coming_up_lines("Supercalifragilisticexpialidociouswaterfallroad" * 2)
    with pytest.raises(ValueError, match="no sights"):
        day_reels.coming_up_lines("  ")


@pytest.mark.parametrize("frame", FRAMES)
@pytest.mark.parametrize("beside", [False, True])
def test_the_card_box_holds_the_sights_inside_the_safe_zone(frame, beside):
    flag = (260 * frame[0] // 1080, 130 * frame[0] // 1080)
    plain = day_reels._title_boxes("Day 21", frame, flag, day_reels.TextLayout(title_beside=beside))
    layout = day_reels.TextLayout(title_beside=beside, title_sub=SIGHTS)
    boxes = day_reels._title_boxes("Day 21", frame, flag, layout)
    assert boxes["title"][3] > plain["title"][3] + 100, "the sights sit inside the card's box"
    assert boxes["title"][1] == plain["title"][1], "the card itself does not move"
    every = day_reels.text_boxes(
        frame, "Day 21", "County Donegal", "This road of mine", flag=flag, layout=layout
    )
    day_reels.check_text_boxes(every, frame)


def test_the_sights_are_burned_with_the_card_and_gone_with_it():
    layout = day_reels.TextLayout(title_sub=SIGHTS)
    vf = day_reels.title_card_filter("Day 21", None, (1080, 1920), layout=layout)
    lines = vf.split("drawtext=")[1:]
    assert len(lines) == 4  # Day 21, Coming up:, two lines of sights
    assert all("enable='lt(t,3)'" in p for p in lines)
    assert "text='Coming up\\:'" in vf and "Assaranca Waterfall" in vf


def test_the_plan_places_the_sights_and_records_them():
    layout, record = day_reels.plan_text_layout(
        (1080, 1920), [], title="Day 21", place="County Donegal", quote="This road of mine",
        flag=(260, 130), coming_up=SIGHTS,
    )  # fmt: skip
    assert layout.title_sub == SIGHTS
    assert record["bands"]["title"]["coming_up"] == [
        "Coming up:",
        "Assaranca Waterfall",
        "and Granny's Pass",
    ]
    vf = day_reels.site_text_filter(
        "Day 21", "County Donegal", None, "This road of mine", frame=(1080, 1920), layout=layout
    )
    assert "Granny" in vf


def test_no_sights_no_line():
    layout, record = day_reels.plan_text_layout((1080, 1920), [], title="Day 21", place="Mayo")
    assert layout.title_sub == "" and "coming_up" not in record["bands"]["title"]


# --- the request ---------------------------------------------------------------------


def _doc(**over):
    doc = {
        "schema": day_reels.REQUEST_SCHEMA,
        "video_file_id": "1-XmsePdmWUzVZ5EVTXZbzet",
        "caption": "County Donegal\n\nWords.",
        "recording_date": "2026-12-06",
    }
    doc.update(over)
    return json.dumps(doc)


def test_a_request_carries_its_sights():
    request = day_reels.parse_request("r.json", _doc(coming_up=f"  {SIGHTS} "))
    assert request.coming_up == SIGHTS
    assert day_reels.parse_request("r.json", _doc()).coming_up == ""


@pytest.mark.parametrize(
    "bad", ["", "  ", "Two\nlines", "x " * 40, 7, "Supercalifragilisticexpialidocious" * 2]
)
def test_a_bad_coming_up_is_refused(bad):
    with pytest.raises(ValueError, match="coming"):
        day_reels.parse_request("r.json", _doc(coming_up=bad))


def test_the_local_hand_over_writes_the_sights():
    doc = day_reels._local_request_doc(
        reel_id="ireland-day21", caption="c", recording_date="2026-12-06",
        journal_url="https://gomoveshift.com/journal/x/", coming_up=f" {SIGHTS}  ",
    )  # fmt: skip
    assert doc["coming_up"] == SIGHTS
    assert "coming_up" not in day_reels._local_request_doc(
        reel_id="r", caption="c", recording_date="2026-12-06", journal_url="u"
    )


# --- the county gate -----------------------------------------------------------------


@pytest.mark.parametrize(
    "sights",
    [SIGHTS, "Clare Island", "Slieve League, County Donegal", "Glengesh Pass, Donegal"],
)
def test_sights_in_the_reels_county_pass(sights):
    assert sights_place_problems(sights, place="County Donegal") == []


@pytest.mark.parametrize(
    "sights", ["Torc Waterfall, County Kerry", "Torc Waterfall, Co. Kerry", "Kerry"]
)
def test_sights_naming_another_county_are_refused(sights):
    (problem,) = sights_place_problems(sights, place="County Donegal")
    assert "County Kerry" in problem and "County Donegal" in problem


def test_no_sights_no_problem():
    assert sights_place_problems("", place="County Donegal") == []


# --- title and descriptions ------------------------------------------------------------


def test_the_sights_lead_every_description_once():
    caption = "County Donegal\n\nWords.\n\n#Ireland"
    led = day_reels.lead_with_sights(caption, SIGHTS)
    assert led == f"{SIGHTS}\n\n{caption}"
    assert day_reels.lead_with_sights(led, SIGHTS) == led
    assert day_reels.lead_with_sights(caption, "") == caption


def test_the_sights_are_the_youtube_title():
    caption = day_reels.lead_with_sights("County Donegal\n\nWords here.", SIGHTS)
    title = day_reels.day_reel_title(
        "Day 21", "County Donegal", caption, "2026-12-06", coming_up=SIGHTS
    )
    assert title == f"Day 21: {SIGHTS}, County Donegal"


def test_day_reels_burns_the_sights_and_leads_every_platform_with_them(tmp_path, monkeypatch):
    import subprocess

    from tests.test_day_reel_rules import _Drive, _process, _request

    def run(cmd, **kw):
        stream = {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}
        return subprocess.CompletedProcess(
            cmd, 0, json.dumps({"format": {"duration": "21.0"}, "streams": [stream]}), ""
        )

    monkeypatch.setattr(subprocess, "run", run)
    live = datetime(2026, 11, 25, 6, tzinfo=timezone.utc)
    outcomes, seen = _process(
        tmp_path, _Drive(r=_request(coming_up=SIGHTS)), live=lambda link: live
    )
    assert [o.state for o in outcomes] == ["enqueued"], outcomes[0].reason
    assert seen[0]["coming_up"] == SIGHTS
    (ledger,) = (tmp_path / "state" / "requests").glob("*.json")
    sidecar = json.loads(open(json.loads(ledger.read_text())["sidecar"]).read())
    payloads = sidecar["shorts"][0]["payloads"]
    assert payloads["youtube"]["title"].startswith(f"Day 10: {SIGHTS}")
    for text in (
        payloads["facebook"]["description"],
        payloads["youtube"]["description"],
        payloads["instagram"]["caption"],
    ):
        assert text.startswith(SIGHTS)


def test_day_reels_refuses_sights_naming_another_county_before_any_render(tmp_path, monkeypatch):
    import subprocess

    from tests.test_day_reel_rules import _Drive, _process, _request

    def run(cmd, **kw):
        stream = {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}
        return subprocess.CompletedProcess(
            cmd, 0, json.dumps({"format": {"duration": "21.0"}, "streams": [stream]}), ""
        )

    monkeypatch.setattr(subprocess, "run", run)
    live = datetime(2026, 11, 25, 6, tzinfo=timezone.utc)
    outcomes, seen = _process(
        tmp_path, _Drive(r=_request(coming_up="Torc Waterfall, County Kerry")),
        live=lambda link: live,
    )  # fmt: skip
    assert [o.state for o in outcomes] == ["refused"]
    assert "County Kerry" in outcomes[0].reason and seen == []


def test_day_reel_title_is_never_a_bare_county():
    from gomoveshift.publishing.day_reels import day_reel_title

    cap = "County Donegal\n\nThe cows came down to the road. Then rain.\n\n#Ireland #Donegal"
    assert day_reel_title("Day 20", "County Donegal", cap, "2026-12-05") == (
        "Day 20: The cows came down to the road."
    )
    assert (
        day_reel_title(
            "Day 21: Assaranca Waterfall and Granny's Pass", "County Donegal", cap, "2026-12-06"
        )
        == "Day 21: Assaranca Waterfall and Granny's Pass, County Donegal"
    )
    named = "Assaranca Waterfall, County Donegal\n\nA lazy Sunday.\n\n#Ireland"
    assert day_reel_title("Day 21", "County Donegal", named, "2026-12-06") == (
        "Day 21: Assaranca Waterfall, County Donegal"
    )
    assert day_reel_title(
        "Day 21", "County Donegal", "County Donegal\n\n#Ireland", "2026-12-06"
    ) == ("Day 21, County Donegal, GoMoveShift")
    assert day_reel_title("Day 9 Donegal", "County Donegal", "Donegal", "2026-12-06") == (
        "Day 9, County Donegal, GoMoveShift"
    )
