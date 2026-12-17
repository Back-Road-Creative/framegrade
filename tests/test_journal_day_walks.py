"""journal-day: walks found in the GPX track and told in one fixed sentence, no model."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone

import pytest

from gomoveshift.journal_day import build
from gomoveshift.journal_day import track as tk
from gomoveshift.journal_day import walks as wk
from tests.test_journal_day_track import FIXTURE, GAZ, NOTES, _day, write_gpx

T0 = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
LAT = 54.84
M_LON = 111_320 * math.cos(math.radians(LAT))  # metres per degree of longitude here
M_LAT = 110_540


def _pt(minute, east_m=0.0, north_m=0.0, base=(LAT, -8.45)):
    return tk.TrackPoint(
        T0 + timedelta(minutes=minute), base[0] + north_m / M_LAT, base[1] + east_m / M_LON
    )


def _track(points):
    return tk.Track(tuple(sorted(points, key=lambda p: p.time)), ("t.gpx",))


def test_the_walk_rules_are_named_constants():
    assert (wk.FOOT_MIN_KMH, wk.FOOT_MAX_KMH) == (0.5, 7.0)
    assert (wk.MIN_WALK_S, wk.MIN_WALK_M, wk.MIN_WALK_REACH_M) == (600, 300, 150)
    assert (wk.PAUSE_MERGE_S, wk.GAP_BREAK_S) == (300, 600)
    assert (wk.DISTANCE_SMALL_STEP_M, wk.DISTANCE_STEP_KM, wk.DURATION_STEP_MIN) == (50, 0.1, 5)


def test_a_drive_then_a_beach_walk_out_and_back(tmp_path):
    track, _ = tk.load_track([FIXTURE])
    walks = wk.find_walks(track)
    assert len(walks) == 1
    walk = walks[0]
    # Parked at 10:15, walking from 10:20; back at the car by 11:00 (one 11 m step after).
    assert walk.start.time == T0 + timedelta(minutes=20)
    assert walk.end.time == T0 + timedelta(minutes=61)
    assert walk.distance_m == pytest.approx(3000, abs=40)
    assert (walk.direction, walk.shape) == ("east", wk.OUT_AND_BACK)
    walk.place, walk.place_is_county = "Narin", False
    assert walk.sentence() == "Walked about 3 km east along Narin, about 40 minutes, out and back."


def test_a_loop_is_told_as_a_loop():
    # A 400 m square walked anticlockwise from its south-west corner, 100 m a minute.
    side = [100, 200, 300, 400]
    xy = [(x, 0) for x in side] + [(400, y) for y in side]
    xy += [(400 - x, 400) for x in side] + [(0, 400 - y) for y in side]
    pts = [_pt(0)] + [_pt(i, x, y) for i, (x, y) in enumerate(xy, 1)]
    walks = wk.find_walks(_track(pts))
    assert len(walks) == 1 and walks[0].shape == wk.LOOP
    walks[0].place, walks[0].place_is_county = "County Donegal", True
    assert (
        walks[0].sentence() == "Walked a loop of about 1.6 km in County Donegal, about 15 minutes."
    )


def test_a_one_way_walk_says_where_it_went():
    pts = [_pt(m, north_m=72 * m) for m in range(0, 16)]  # 1.08 km north in 15 minutes
    walk = wk.find_walks(_track(pts))[0]
    assert (walk.shape, walk.direction) == (wk.ONE_WAY, "north")
    walk.place, walk.place_is_county = "Narin", False
    assert walk.sentence() == "Walked about 1.1 km north from Narin, about 15 minutes."


def test_a_short_stop_is_not_a_walk():
    # Drive, a 6-minute stroll round a viewpoint (about 200 m), drive on.
    drive_in = [_pt(m, east_m=600 * m) for m in range(0, 5)]
    stroll = [_pt(4 + m, east_m=2400 + 35 * m) for m in range(1, 7)]
    drive_on = [_pt(10 + m, east_m=2610 + 600 * m) for m in range(1, 5)]
    assert wk.find_walks(_track(drive_in + stroll + drive_on)) == []


def test_wander_while_parked_is_not_a_walk():
    # GPS jitter of about 20 m a minute for half an hour adds up to 600 m, going nowhere.
    pts = [_pt(m, east_m=20 if m % 2 else 0) for m in range(0, 31)]
    assert wk.find_walks(_track(pts)) == []


def test_a_gps_gap_ends_a_walk_and_short_pauses_are_merged():
    out = [_pt(m, east_m=75 * m) for m in range(0, 13)]  # 12 minutes, 900 m
    pause = [_pt(12 + m, east_m=900) for m in range(1, 4)]  # 3 minutes standing: kept
    on = [_pt(15 + m, east_m=900 + 75 * m) for m in range(1, 6)]  # 5 more minutes
    # Then the phone loses the sky for 20 minutes: the second part is a walk of its own.
    later = [_pt(40 + m, east_m=2000 + 75 * m) for m in range(0, 13)]
    walks = wk.find_walks(_track(out + pause + on + later))
    assert [(w.start.time, w.end.time) for w in walks] == [
        (T0, T0 + timedelta(minutes=20)),
        (T0 + timedelta(minutes=40), T0 + timedelta(minutes=52)),
    ]
    assert walks[0].distance_m == pytest.approx(1275, abs=5)


def test_photos_taken_during_a_walk_join_it():
    track, _ = tk.load_track([FIXTURE])
    walks = wk.find_walks(track)
    wk.attach_photos(
        walks,
        {
            "before.jpg": T0 + timedelta(minutes=5),
            "b.jpg": T0 + timedelta(minutes=45),
            "a.jpg": T0 + timedelta(minutes=30),
            "after.jpg": T0 + timedelta(minutes=70),
        },
    )
    assert walks[0].photos == ["a.jpg", "b.jpg"]


@pytest.mark.parametrize(
    "metres, text",
    [(120, "100 m"), (20, "50 m"), (975, "1 km"), (2349, "2.3 km"), (2351, "2.4 km")],
)
def test_distance_rounding(metres, text):
    assert wk.distance_text(metres) == text


@pytest.mark.parametrize(
    "minutes, text",
    [(1, "5 minutes"), (44, "45 minutes"), (61, "1 hour"), (77, "1 hour 15 minutes"),
     (130, "2 hours 10 minutes")],
)  # fmt: skip
def test_duration_rounding(minutes, text):
    assert wk.duration_text(minutes * 60) == text


@pytest.mark.parametrize(
    "deg, word",
    [(0, "north"), (44, "northeast"), (90, "east"), (181, "south"), (300, "northwest"),
     (350, "north")],
)  # fmt: skip
def test_compass(deg, word):
    assert wk.compass(deg) == word


def test_the_build_writes_the_walks_with_their_place_and_photos(tmp_path):
    folder, gpx, gaz = _day(tmp_path)
    out = tmp_path / "out"
    result = build.run(
        folder, NOTES, 20, out, "ireland-2026-11", gazetteer=gaz,
        hints={"country": "Ireland", "region": "Donegal"}, gpx_dir=gpx, time_zone="Europe/Dublin",
    )  # fmt: skip
    assert result.errors == [], result.errors
    sentence = "Walked about 3 km east along Narin, about 40 minutes, out and back."
    doc = json.loads((out / build.WALKS_NAME).read_text())
    assert doc["schema"] == build.WALKS_SCHEMA and len(doc["walks"]) == 1
    walk = doc["walks"][0]
    assert walk["sentence"] == sentence and walk["photos"] == ["A_walk.jpg", "B_walk.jpg"]
    assert walk["start"] == "2026-12-05T10:20:00+00:00" and walk["place"] == "Narin"
    assert json.loads((out / "run.json").read_text())["walks"][0]["sentence"] == sentence
    review = json.loads((_picks(out) / build.REVIEW_FILE).read_text())
    assert review["walks"] == [sentence]
    # The post text ends with it, and the Approve preview's diff shows it as added.
    post = (_picks(out) / "post.txt").read_text()
    assert post.rstrip().endswith("\n\n" + sentence)
    assert [op for op, words in review["changes"] if "out and back" in words] == ["+"]


def test_a_walk_far_from_every_named_place_is_told_by_its_county(tmp_path):
    folder, gpx, gaz = _day(tmp_path)
    gaz.write_text(GAZ.replace("54.8400\t-8.4500", "54.9900\t-8.1000"), encoding="utf-8")
    out = tmp_path / "out"
    result = build.run(
        folder, NOTES, 20, out, "ireland-2026-11", gazetteer=gaz,
        hints={"country": "Ireland", "region": "Donegal"}, gpx_dir=gpx, time_zone="Europe/Dublin",
    )  # fmt: skip
    assert result.errors == [], result.errors
    assert result.walks[0].sentence() == (
        "Walked about 3 km east in County Donegal, about 40 minutes, out and back."
    )


def test_the_walk_paragraph_is_the_walks_sentences_in_order_and_absent_without_walks():
    from gomoveshift.journal_day import ai

    draft = ai.Draft(heading="Day 20", paragraphs=[{"text": "We walked.", "photos": ["a"]}])
    assert (
        build.post_text(draft, {"a": 1}) == "# Day 20\n\nWe walked.\n[photo 1]\n"
    )  # words, then their photo
    one, two = (wk.Walk(_pt(0), _pt(15), [], d, "east", wk.ONE_WAY) for d in (1080, 2349))
    for w, place in ((one, "Narin"), (two, "Ardara")):
        w.place, w.place_is_county = place, False
    paragraph = build.walk_paragraph([one, two])
    assert paragraph == (
        "Walked about 1.1 km east from Narin, about 15 minutes. "
        "Walked about 2.3 km east from Ardara, about 15 minutes."
    )
    assert build.post_text(draft, {"a": 1}, [one, two]).endswith(
        f"We walked.\n[photo 1]\n\n{paragraph}\n"
    )
    assert build.walk_paragraph([]) == ""


def _picks(out):
    """The one picks folder a build wrote (named by the day's date)."""
    (folder,) = out.glob("* post picks")
    return folder
