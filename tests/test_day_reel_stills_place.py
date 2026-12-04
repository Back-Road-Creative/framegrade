"""A photo reel's place line, from its stills' GPS (the plan's per-still records):
the same rule as a clip's, with each still's fix in the trace; no still placed by
GPS falls back to the no-GPS rule (a named county or broader area, else none)."""

from __future__ import annotations

from gomoveshift.publishing import day_reels
from tests.test_day_reel_rules import DONEGAL, DUNGLOE_HIT, _hits

AT = (55.1300, -8.3000)  # beside Dungloe
FAR = (55.3000, -8.3000)  # ~19 km north


def _fix(lat, lon, source="exif"):
    return {"lat": lat, "lon": lon, "source": source, "read_at": None}


def _check(gps, place, hits=(), county=DONEGAL):
    return day_reels.checked_place_from_stills(
        gps, place, county_of=lambda lat, lon: county, places_fn=_hits(*hits)
    )


def test_a_town_stands_when_any_still_was_taken_there():
    shown, note = _check([_fix(*FAR), _fix(*AT)], "Dungloe", [DUNGLOE_HIT])
    assert shown == "Dungloe" and note == ""


def test_a_town_no_still_reaches_falls_back_to_the_county_naming_the_pins():
    gps = [_fix(*FAR, source="google-photos-pin"), None]
    shown, note = _check(gps, "Dungloe", [DUNGLOE_HIT])
    assert shown == "County Donegal"
    assert "1 of 2 still(s) placed by GPS, 1 of them by Google Photos map pin" in note


def test_no_place_named_burns_the_first_fixs_county():
    shown, note = _check([None, _fix(*AT)], "")
    assert shown == "County Donegal" and "the clip's county" in note


def test_no_still_with_gps_follows_the_no_gps_rule():
    county = ("County Donegal", 54.9, -8.0, "boundary", "county")
    shown, note = _check([None, None], "County Donegal", [county])
    assert shown == "County Donegal" and "no reel still has GPS" in note
    shown, note = _check([None], "Dungloe", [DUNGLOE_HIT])
    assert shown == "" and "no reel still has GPS" in note


def test_a_zeroed_fix_counts_as_no_gps():
    shown, note = _check([_fix(0.0, 0.0)], "Dungloe", [DUNGLOE_HIT])
    assert shown == "" and "no reel still has GPS" in note
