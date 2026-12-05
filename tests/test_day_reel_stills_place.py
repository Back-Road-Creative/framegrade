"""A photo reel's place line, from its stills' GPS (the plan's per-still records):
the same rule as a clip's, with each still's fix in the trace; no still placed by
GPS falls back to the no-GPS rule (a named county or broader area, else none)."""

from __future__ import annotations

from pathlib import Path

import pytest

from gomoveshift.publishing import day_reels
from tests.test_day_reel_rules import DONEGAL, DUNGLOE_HIT, _hits

try:  # the readability floor, framegrade PR #832 (feat/place-label-min-height)
    from gomoveshift.publishing.day_reels import fit_place_label
except ImportError:  # pragma: no cover -- #832 not merged on this branch yet
    fit_place_label = None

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


#: One county-level name, about 190 characters with no comma: it can never be read on
#: two lines at the place line's floor (``fit_place_label``), so it is never burned.
LONG_REGION = " ".join(["Ballyconneelyandcashelmore"] * 7)
NO_FLOOR = (
    "fit_place_label (PR #832, the place line's readability floor) is not importable on "
    "this branch; this guard runs once #832 and #814 are both in, and fails if the no-GPS "
    "place path (_place_without_gps) burns a label without the floor"
)


@pytest.mark.skipif(fit_place_label is None, reason=NO_FLOOR)
def test_the_no_gps_place_path_never_skips_the_readability_floor():
    """A named county or broader area stands with no GPS fix, but it must still be
    readable: a name too long for two lines at the floor is not burned (no GPS, so no
    county to fall back on), on the clip path and the photo-reel stills path alike."""
    hits = _hits((LONG_REGION, 53.4, -9.9, "boundary", "county"))
    assert day_reels.names_county_or_broader(LONG_REGION, hits) == (True, "")
    shown, note = fit_place_label(LONG_REGION, "")
    assert shown == "" and note, "the floor itself refuses this name"
    stills = day_reels.checked_place_from_stills([None], LONG_REGION, places_fn=hits)
    burned, why = stills
    assert burned == "", f"no-GPS path burned an unreadable place: {burned!r}"
    assert why, "what was not shown, and why, is said"
    # A phone clip with no GPS no longer takes this path: with no GPX either it is refused.
    with pytest.raises(day_reels.PlaceNotFoundError):
        day_reels.checked_place(
            Path("clip.mp4"), LONG_REGION, locate=lambda _source: None, places_fn=hits
        )
