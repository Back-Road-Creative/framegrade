"""A day reel's on-screen words match what is on screen (owner, 2026-12-06): the day's
sights are the opening card over the flag in place of "Day N", never "coming up"; the
quote goes over the one shot it was approved for; the title is never a bare county;
the story of a reel past 60 s is the same reel sped up."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
from datetime import datetime, timezone

import pytest
from _quote_helpers import quote_source

from gomoveshift.publishing import day_reels, reel_sights, story_variant
from gomoveshift.publishing.reel_sights import (
    Shot,
    card_shot_problems,
    parse_shots,
    quote_start_for,
    sights_place_problems,
    time_word_problems,
)

SIGHTS = "Assaranca Waterfall and Granny's Pass"
SHOTS = [
    {"start": 0, "end": 26.9, "label": "Assaranca Waterfall"},
    {"start": 26.9, "end": 35.5, "label": "Assaranca Waterfall photos"},
    {"start": 35.5, "end": 75.7, "label": "Granny's Pass"},
    {"start": 75.7, "end": 82.3, "label": "Granny's Pass photos"},
    {"start": 82.3, "end": 98.6, "label": "sheep drive"},
]
CARD, GAP, QUOTE = (
    day_reels.TITLE_CARD_SECONDS,
    day_reels.QUOTE_GAP_SECONDS,
    day_reels.QUOTE_SECONDS,
)


# --- the card is the sights, never "coming up" ----------------------------------------


def test_the_sights_are_the_card_in_place_of_day_n():
    link = "https://gomoveshift.com/journal/ireland/#day-21"
    request = day_reels.parse_request("r.json", _doc(sights=f"  {SIGHTS} "))
    assert request.sights == SIGHTS
    assert day_reels.title_card_text(request, link) == SIGHTS
    # without sights the caption itself must lead with what the reel shows, never the
    # place alone (``reel_title.caption_lead_problem``)
    plain = _doc(caption="Cows on the hill, County Donegal\n\nWords.")
    assert (
        day_reels.title_card_text(day_reels.parse_request("r.json", plain), link)
        == "Sun 6 Dec 2026"
    )
    with pytest.raises(ValueError, match="names no day"):
        day_reels.title_card_text(request, "https://gomoveshift.com/journal/ireland/")


@pytest.mark.parametrize(
    "words",
    [
        "Coming up: Assaranca Waterfall",
        "Up next, Granny's Pass",
        "Granny's Pass later",
        "Still to come: the sheep",
        "Next: Granny's Pass",
    ],
)
def test_a_card_that_points_to_another_time_is_refused(words):
    assert time_word_problems(words)
    with pytest.raises(ValueError, match="what is on screen"):
        day_reels.parse_request("r.json", _doc(sights=words))


def test_plain_sights_say_no_time():
    assert time_word_problems(SIGHTS) == []


@pytest.mark.parametrize("bad", ["", "  ", "Two\nlines", "x " * 40, 7])
def test_bad_sights_are_refused(bad):
    with pytest.raises(ValueError, match="sights"):
        day_reels.parse_request("r.json", _doc(sights=bad))


@pytest.mark.parametrize(
    "sights", [SIGHTS, "Clare Island", "Slieve League, County Donegal", "Glengesh Pass, Donegal"]
)
def test_sights_in_the_reels_county_pass(sights):
    assert sights_place_problems(sights, place="County Donegal") == []


@pytest.mark.parametrize(
    "sights", ["Torc Waterfall, County Kerry", "Torc Waterfall, Co. Kerry", "Kerry"]
)
def test_sights_naming_another_county_are_refused(sights):
    (problem,) = sights_place_problems(sights, place="County Donegal")
    assert "County Kerry" in problem and "County Donegal" in problem


# --- shots: the card names what is under it; the quote goes over its own shot ----------


def test_shots_are_read_in_order_and_checked():
    shots = parse_shots(SHOTS)
    assert shots[0] == Shot(0.0, 26.9, "Assaranca Waterfall") and shots[-1].end == 98.6
    for bad, why in [
        ([], "non-empty"),
        ([{"start": 1, "end": 2, "label": "a"}], "must start at 0"),
        (
            [{"start": 0, "end": 2, "label": "a"}, {"start": 3, "end": 4, "label": "b"}],
            "start at 2",
        ),
        ([{"start": 0, "end": 2, "label": "a"}, {"start": 2, "end": 4, "label": "A"}], "twice"),
        ([{"start": 0, "end": 2}], "exactly"),
        ([{"start": 0, "end": "2", "label": "a"}], "numbers"),
    ]:
        with pytest.raises(ValueError, match=why):
            parse_shots(bad)


def test_the_card_must_name_the_shot_under_it():
    shots = parse_shots(SHOTS)
    assert card_shot_problems(SIGHTS, shots, CARD) == []
    (problem,) = card_shot_problems("Granny's Pass", shots, CARD)
    assert "Assaranca Waterfall" in problem
    short = parse_shots(
        [{"start": 0, "end": 2, "label": "waterfall"}, {"start": 2, "end": 9, "label": "pass"}]
    )
    assert len(card_shot_problems("waterfall", short, CARD)) == 1  # the pass is up at 2-3 s too


def test_the_quote_is_centred_in_its_shot_never_across_a_cut():
    shots = parse_shots(SHOTS)
    start = quote_start_for("sheep drive", shots, card_seconds=CARD, gap=GAP, seconds=QUOTE)
    assert 82.3 <= start and start + QUOTE <= 98.6
    assert start == pytest.approx(82.3 + (16.3 - QUOTE) / 2, abs=0.01)
    first = quote_start_for("Assaranca Waterfall", shots, card_seconds=CARD, gap=GAP, seconds=QUOTE)
    assert first >= CARD + GAP, "never under the card"
    with pytest.raises(ValueError, match="not one of the reel's shots"):
        quote_start_for("the beach", shots, card_seconds=CARD, gap=GAP, seconds=QUOTE)
    tight = parse_shots(
        [{"start": 0, "end": 10, "label": "a"}, {"start": 10, "end": 13, "label": "b"}]
    )
    with pytest.raises(ValueError, match="needs 5 s inside 'b'"):
        quote_start_for("b", tight, card_seconds=CARD, gap=GAP, seconds=QUOTE)


def test_a_request_with_shots_and_a_quote_must_name_the_quotes_shot():
    with pytest.raises(ValueError, match="quote_shot"):
        day_reels.parse_request(
            "r.json", _doc(quote="Ride on", quote_source=quote_source(), shots=SHOTS)
        )
    with pytest.raises(ValueError, match="not one of the reel's shots"):
        day_reels.parse_request(
            "r.json",
            _doc(quote="Ride on", quote_source=quote_source(), shots=SHOTS, quote_shot="beach"),
        )
    with pytest.raises(ValueError, match="needs both"):
        day_reels.parse_request("r.json", _doc(shots=SHOTS, quote_shot="sheep drive"))
    request = day_reels.parse_request(
        "r.json",
        _doc(
            quote="Ride on",
            quote_source=quote_source(),
            shots=SHOTS,
            quote_shot="sheep drive",
            sights=SIGHTS,
        ),
    )
    assert request.quote_shot == "sheep drive" and len(request.shots) == 5


def test_the_quote_window_follows_its_start():
    assert day_reels.quote_window(CARD) == (CARD + GAP, CARD + GAP + QUOTE)
    assert day_reels.quote_window(CARD, 87.95) == (87.95, 87.95 + QUOTE)
    vf = day_reels.quote_filter("Ride on", CARD, at=87.95)
    assert "between(t,87.95,92.95)" in vf


def test_the_local_hand_over_writes_sights_shots_and_quote_shot():
    doc = day_reels._local_request_doc(
        reel_id="ireland-day21", caption="c", recording_date="2026-12-06",
        journal_url="https://gomoveshift.com/journal/x/", sights=f" {SIGHTS}  ",
        shots=SHOTS, quote="Ride on", quote_shot="sheep drive",
    )  # fmt: skip
    assert doc["sights"] == SIGHTS and doc["shots"] == SHOTS and doc["quote_shot"] == "sheep drive"
    bare = day_reels._local_request_doc(
        reel_id="r", caption="c", recording_date="2026-12-06", journal_url="u"
    )
    assert not {"sights", "shots", "quote_shot"} & set(bare)


# --- title and descriptions -------------------------------------------------------------


def test_the_sights_lead_every_description_once():
    caption = "County Donegal\n\nWords.\n\n#Ireland"
    led = day_reels.lead_with_sights(caption, SIGHTS)
    assert led == f"{SIGHTS}\n\n{caption}"
    assert day_reels.lead_with_sights(led, SIGHTS) == led
    assert day_reels.lead_with_sights(caption, "") == caption


def test_the_title_leads_with_the_day_and_the_sights():
    caption = day_reels.lead_with_sights("County Donegal\n\nWords here.", SIGHTS)
    title = day_reels.day_reel_title("Day 21", "County Donegal", caption, "2026-12-06", SIGHTS)
    assert title == f"Day 21: {SIGHTS}, County Donegal"


def test_day_reel_title_is_never_a_bare_county():
    title = day_reels.day_reel_title
    cap = "County Donegal\n\nThe cows came down to the road. Then rain.\n\n#Ireland #Donegal"
    assert (
        title("Day 20", "County Donegal", cap, "2026-12-05")
        == "Day 20: The cows came down to the road."
    )
    named = "Assaranca Waterfall, County Donegal\n\nA lazy Sunday.\n\n#Ireland"
    assert (
        title("Day 21", "County Donegal", named, "2026-12-06")
        == "Day 21: Assaranca Waterfall, County Donegal"
    )
    assert title("Day 21", "County Donegal", "County Donegal\n\n#Ireland", "2026-12-06") == (
        "Day 21, County Donegal, GoMoveShift"
    )
    assert (
        title("Day 9", "County Donegal", "Donegal", "2026-12-06")
        == "Day 9, County Donegal, GoMoveShift"
    )


# --- the whole request through day-reels -------------------------------------------------


def _probe(monkeypatch, seconds="21.0"):
    def run(cmd, **kw):
        stream = {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}
        return subprocess.CompletedProcess(
            cmd, 0, json.dumps({"format": {"duration": seconds}, "streams": [stream]}), ""
        )

    monkeypatch.setattr(subprocess, "run", run)


def test_day_reels_puts_the_sights_on_the_card_and_at_the_head_of_every_platform(
    tmp_path, monkeypatch
):
    from tests.test_day_reel_rules import _Drive, _process, _request

    _probe(monkeypatch)
    live = datetime(2026, 11, 25, 6, tzinfo=timezone.utc)
    outcomes, seen = _process(tmp_path, _Drive(r=_request(sights=SIGHTS)), live=lambda link: live)
    assert [o.state for o in outcomes] == ["enqueued"], outcomes[0].reason
    assert seen[0]["title"] == SIGHTS
    (ledger,) = (tmp_path / "state" / "requests").glob("*.json")
    sidecar = json.loads(open(json.loads(ledger.read_text())["sidecar"]).read())
    payloads = sidecar["shorts"][0]["payloads"]
    assert payloads["youtube"]["title"].startswith(f"Wed 25 Nov 2026: {SIGHTS}")
    for text in (
        payloads["facebook"]["description"],
        payloads["youtube"]["description"],
        payloads["instagram"]["caption"],
    ):
        assert text.startswith(SIGHTS)


def test_day_reels_places_the_quote_over_its_shot(tmp_path, monkeypatch):
    from tests.test_day_reel_rules import _Drive, _process, _request

    _probe(monkeypatch)
    live = datetime(2026, 11, 25, 6, tzinfo=timezone.utc)
    r = _request(
        sights=SIGHTS,
        shots=SHOTS,
        quote="Ride on",
        quote_shot="sheep drive",
        quote_source=quote_source(),
    )
    # A quote is checked for the places it names, so the run carries the gazetteer fixture.
    gaz = Path(__file__).parent / "fixtures" / "geonames_IE_quote_places.txt"
    outcomes, seen = _process(
        tmp_path,
        _Drive(r=r),
        live=lambda link: live,
        gazetteer=gaz,
        quote_county=lambda source, fixes: "County Donegal",
    )
    assert [o.state for o in outcomes] == ["enqueued"], outcomes[0].reason
    assert seen[0]["quote_at"] == pytest.approx(87.95, abs=0.01)


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"sights": "Torc Waterfall, County Kerry"}, "County Kerry"),
        ({"sights": "Granny's Pass", "shots": SHOTS}, "does not name it"),
        (
            {"shots": [{"start": 0, "end": 130.0, "label": "Day 10"}]},
            "story would play",
        ),
    ],
)
def test_day_reels_refuses_before_any_render(tmp_path, monkeypatch, over, why):
    from tests.test_day_reel_rules import _Drive, _process, _request

    _probe(monkeypatch)
    live = datetime(2026, 11, 25, 6, tzinfo=timezone.utc)
    outcomes, seen = _process(tmp_path, _Drive(r=_request(**over)), live=lambda link: live)
    assert [o.state for o in outcomes] == ["refused"]
    assert why in outcomes[0].reason and seen == []


# --- the story: the same reel, sped up ---------------------------------------------------


def test_story_speed_fits_the_limit_and_refuses_past_2x():
    assert story_variant.story_speed(58.0) == 1.0
    speed = story_variant.story_speed(98.6)
    assert speed == 1.68 and 98.6 / speed <= story_variant.STORY_MAX_SECONDS
    assert story_variant.story_length_problems(98.6) == []
    (problem,) = story_variant.story_length_problems(130.0)
    assert "2x" in problem


def _probe_and_encode(tmp_path, monkeypatch, *, stream="h264,yuv420p", story=b"story"):
    """``subprocess.run`` for the story: ffprobe answers ``stream`` for the video stream,
    40 s for a duration and one audio stream; ffmpeg writes ``story``. Returns the calls."""
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[0] == "ffprobe" and "stream=codec_name,pix_fmt" in cmd:
            return subprocess.CompletedProcess(cmd, 0, f"{stream}\n", "")
        if cmd[0] == "ffprobe" and "format=duration" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "40.0\n", "")
        if cmd[0] == "ffprobe":
            return subprocess.CompletedProcess(cmd, 0, "1\n", "")
        (tmp_path / "r.story.mp4").write_bytes(story)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    return calls


def test_a_short_reel_in_the_story_spec_is_its_own_story(tmp_path, monkeypatch):
    reel = tmp_path / "r.mp4"
    reel.write_bytes(b"x")
    calls = _probe_and_encode(tmp_path, monkeypatch)
    assert story_variant.story_video(reel, 40.0) == (reel, 40.0)
    assert not [c for c in calls if c[0] == "ffmpeg"]


def test_a_short_reel_over_the_story_size_cap_gets_a_story_that_fits(tmp_path, monkeypatch):
    """The Baltimore reel (Dec 7): 37 s, 103.5 MB. Instagram stories take 100 MB at most
    ("File size: 100MB maximum"), and rupload answered ProcessingFailedError."""
    monkeypatch.setattr(story_variant, "STORY_MAX_BYTES", 10)
    reel = tmp_path / "r.mp4"
    reel.write_bytes(b"x" * 20)
    calls = _probe_and_encode(tmp_path, monkeypatch)
    path, seconds = story_variant.story_video(reel, 37.0)
    assert path.name == "r.story.mp4" and seconds == pytest.approx(40.0)
    encode = next(c for c in calls if c[0] == "ffmpeg")
    assert "libx264" in encode and "yuv420p" in encode and "-maxrate" in encode
    assert not any("setpts=PTS/" in part for part in encode), "never sped up when it fits"
    assert not any("atempo" in part for part in encode)


def test_a_10_bit_reel_gets_an_8_bit_story(tmp_path, monkeypatch):
    reel = tmp_path / "r.mp4"
    reel.write_bytes(b"x")
    calls = _probe_and_encode(tmp_path, monkeypatch, stream="hevc,yuv420p10le")
    path, _seconds = story_variant.story_video(reel, 37.0)
    assert path.name == "r.story.mp4"
    encode = next(c for c in calls if c[0] == "ffmpeg")
    assert encode[encode.index("-pix_fmt") + 1] == "yuv420p"


def test_a_reel_that_cannot_be_probed_gets_a_story_made_to_the_spec(tmp_path, monkeypatch):
    reel = tmp_path / "r.mp4"
    reel.write_bytes(b"x")
    calls = _probe_and_encode(tmp_path, monkeypatch, stream="")
    assert story_variant.story_video(reel, 37.0)[0].name == "r.story.mp4"
    assert [c for c in calls if c[0] == "ffmpeg"]


def test_a_story_version_still_over_the_size_cap_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(story_variant, "STORY_MAX_BYTES", 10)
    reel = tmp_path / "r.mp4"
    reel.write_bytes(b"x" * 20)
    _probe_and_encode(tmp_path, monkeypatch, story=b"y" * 20)
    with pytest.raises(RuntimeError, match="over"):
        story_variant.story_video(reel, 37.0)
    assert not (tmp_path / "r.story.mp4").exists()


def test_the_story_bitrate_keeps_the_longest_story_under_the_size_cap():
    """The cap that holds the file under STORY_MAX_BYTES at 59 s, never past Meta's 25 Mbps."""
    bps = story_variant.story_video_bitrate(story_variant.STORY_MAX_SECONDS)
    audio = story_variant.STORY_AUDIO_BPS
    assert (bps + audio) * story_variant.STORY_MAX_SECONDS / 8 < story_variant.STORY_MAX_BYTES
    assert story_variant.story_video_bitrate(5.0) <= story_variant.STORY_MAX_VIDEO_BPS < 25_000_000


def test_a_long_reel_gets_a_sped_up_story_made_once(tmp_path, monkeypatch):
    reel = tmp_path / "r.mp4"
    reel.write_bytes(b"approved reel")
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[0] == "ffprobe" and "format=duration" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "58.69\n", "")
        if cmd[0] == "ffprobe":
            return subprocess.CompletedProcess(cmd, 0, "1\n", "")
        (tmp_path / "r.story.mp4").write_bytes(b"story")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    path, seconds = story_variant.story_video(reel, 98.6)
    assert path.name == "r.story.mp4" and seconds == pytest.approx(58.69)
    encode = next(c for c in calls if c[0] == "ffmpeg")
    assert "setpts=PTS/1.68,fps=30" in encode and "atempo=1.68" in encode
    calls.clear()
    assert story_variant.story_video(reel, 98.6) == (path, pytest.approx(58.69))
    assert not [c for c in calls if c[0] == "ffmpeg"], "made once, reused"
    reel.write_bytes(b"a changed reel")
    story_variant.story_video(reel, 98.6)
    assert [c for c in calls if c[0] == "ffmpeg"], "a changed reel is made again"


def test_a_story_too_fast_is_refused(tmp_path):
    reel = tmp_path / "r.mp4"
    reel.write_bytes(b"x")
    with pytest.raises(ValueError, match="2x"):
        story_variant.story_video(reel, 130.0)


def _doc(**over):
    doc = {
        "schema": day_reels.REQUEST_SCHEMA,
        "video_file_id": "1-XmsePdmWUzVZ5EVTXZbzet",
        "caption": "County Donegal\n\nWords.",
        "recording_date": "2026-12-06",
    }
    doc.update(over)
    return json.dumps(doc)


assert reel_sights  # the module under test


@pytest.mark.parametrize("frame", [(1080, 1920), (720, 1280)])
def test_the_sights_card_and_a_late_quote_pass_the_safe_zone(frame):
    from gomoveshift import reel_safe_zone

    flag_w = round(frame[0] * 0.24 / 2) * 2
    layout, record = day_reels.plan_text_layout(
        frame, [], title=SIGHTS, place="County Donegal", quote="Ride on",
        flag=(flag_w, flag_w * 2 // 3), quote_at=87.95,
    )  # fmt: skip
    assert record["bands"]["title"]["lines"] == 2
    vf = day_reels.site_text_filter(
        SIGHTS, "County Donegal", None, "Ride on", frame=frame, layout=layout, quote_at=87.95
    )
    reel_safe_zone.check_filter_graph(vf, *frame)
    assert "between(t,87.95,92.95)" in vf and "enable='lt(t,3)'" in vf
