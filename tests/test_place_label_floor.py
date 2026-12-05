"""The place line has a readable floor: a name too long for it is wrapped to two
lines, then swapped for the clip's county, then not burned at all, with why on the
record. It is never shrunk under the floor and never cut mid-word."""

import subprocess
from pathlib import Path

import pytest

from gomoveshift import reel_safe_zone as rsz
from gomoveshift import reel_subject
from gomoveshift.pipeline.ffmpeg_filters import FONT_PATH, escape_ffmpeg_text
from gomoveshift.publishing import day_reels

FRAMES = [(1080, 1920), (720, 1280), (2160, 3840), (1920, 1080)]
#: The fault drill's place: 191 characters, every word short.
LONG = ("Township of " + "Long Name " * 18).strip()
COUNTY = "County Donegal"
#: Too long for one line at the floor, short enough for two.
TWO_LINES = "Glenveagh National Park Visitor Centre, County Donegal"
AT = (55.1300, -8.3000)
DONEGAL = {"county": COUNTY, "state": "", "country": "Ireland"}


def _line_px(size, frame):
    return day_reels._text_height(min(frame) * size)


def test_the_floor_is_one_constant_in_the_safe_zone_module_and_fits_the_font_floor():
    assert rsz.LINE_MIN == 0.04
    assert rsz.min_line_px(1080, 1920) == pytest.approx(43.2)
    # The font floor's own line in the burn's font clears it, so the two never disagree.
    for frame in FRAMES:
        assert _line_px(rsz.TEXT_MIN, frame) >= rsz.min_line_px(*frame) - 0.5


def test_the_drills_191_character_place_is_never_drawn_below_the_floor():
    assert len(LONG) == 191
    for frame in FRAMES:
        with pytest.raises(ValueError, match="too long to read"):
            day_reels.place_lines(LONG, frame)
        with pytest.raises(ValueError, match="too long to read"):  # the drill's own call
            day_reels.text_boxes(frame, place=LONG)
        shown, note = day_reels.fit_place_label(LONG, "", frame)
        assert shown == "" and "no place shown" in note and "line floor" in note


def test_a_long_place_wraps_to_two_whole_word_lines_at_or_above_the_floor():
    for frame in FRAMES[:3]:  # the 9:16 frames, where width is tightest
        size, lines = day_reels.place_lines(TWO_LINES, frame)
        assert len(lines) == 2 and " ".join(lines) == TWO_LINES, "split at a space, never cut"
        assert size >= rsz.TEXT_MIN
        assert _line_px(size, frame) >= rsz.min_line_px(*frame) - 0.5
        assert day_reels.fit_place_label(TWO_LINES, COUNTY, frame) == (TWO_LINES, "")
        vf = day_reels.place_filter(TWO_LINES, frame)
        rsz.check_filter_graph(vf, *frame)  # both lines inside the zone, readable


def test_a_place_too_long_even_for_two_lines_falls_back_to_the_county():
    for frame in FRAMES:
        shown, note = day_reels.fit_place_label(LONG, COUNTY, frame)
        assert shown == COUNTY
        assert "cannot fit" in note and f"county {COUNTY!r} shown" in note


def test_a_county_too_long_too_means_no_place_line_and_says_why():
    county = ("Municipal District of " + "Long Name " * 16).strip()
    shown, note = day_reels.fit_place_label(LONG, county)
    assert shown == "" and "nor can the county" in note and "no place shown" in note
    shown, note = day_reels.fit_place_label(county, county)
    assert shown == "" and "no place shown" in note


@pytest.mark.parametrize(
    "place", ["Dooey Beach", COUNTY, "Glenveagh National Park, County Donegal"]
)
def test_a_normal_place_is_unchanged(place):
    before = day_reels.place_lines(place)
    assert day_reels.fit_place_label(place, COUNTY) == (place, "")
    assert day_reels.place_lines(place) == before
    assert day_reels.place_font_size(COUNTY) == 0.045, "the usual one-line size"


def test_a_verified_place_too_long_to_read_shows_the_clips_county():
    # The named place passes the GPS check (a hit at the clip) but cannot be read.
    hit = (LONG, AT[0] + 0.001, AT[1] - 0.001, "place", "town")
    shown, note = day_reels.checked_place(
        Path("reel.mp4"),
        LONG,
        locate=lambda path: AT,
        county_of=lambda lat, lon: DONEGAL,
        places_fn=lambda query: [hit],
    )
    assert shown == COUNTY and "cannot fit" in note


def test_the_guard_refuses_a_line_measured_under_the_floor():
    vf = (
        f"drawtext=fontfile='{FONT_PATH}':text='{escape_ffmpeg_text('County Donegal')}'"
        ":fontsize=40:fontcolor=white:box=1:boxcolor=black@0.45:boxborderw=8:x='400':y='600'"
    )
    rsz.check_filter_graph(vf, 1080, 1920)  # 40 px DejaVu Sans Bold: a 48 px line

    def squat(font, size, text):  # a font whose lines are short for their size
        return len(text) * size * 0.6, size * 0.9

    with pytest.raises(rsz.SafeZoneError, match="too small to read.*px line"):
        rsz.check_filter_graph(vf, 1080, 1920, measure=squat)


def test_a_place_unreadable_on_the_real_frame_is_not_burned_and_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(day_reels, "_frame_size", lambda source: (1080, 1920))
    # The subject scan reads real frames; there are none here (no subject).
    monkeypatch.setattr(reel_subject, "track_clip", lambda source, frame: [])
    cmds = []

    def run(cmd, **kw):
        cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"burned")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    report = {}
    day_reels.burn_site_text(tmp_path / "in.mp4", tmp_path / "out.mp4", place=LONG, report=report)
    (cmd,) = cmds
    vf = cmd[cmd.index("-vf") + 1]
    assert "Long Name" not in vf and "gomoveshift.com" in vf
    assert "no place shown" in report["place_note"]
    for box in rsz.check_filter_graph(vf, 1080, 1920):
        assert box.box[3] - box.box[1] >= rsz.min_line_px(1080, 1920)
