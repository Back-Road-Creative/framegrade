"""A Short's place label must name a town the clip is at, never a landmark it
doesn't show.

Galley Head #6 (2026-12-01): a 37 s clip on the R598 inland, hedges and
fields, burned "Owenahincha". The reverse geocoder voted the townland, a
same-name place lay within the LF's 2 km trace rule, and viewers read the
label as Owenahincha Beach. These tests pin that case and its neighbours with
typed search hits ``(name, lat, lon, class, kind)``.

All offline: ``dominant_location`` is patched and ``places_fn`` is injected.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from gomoveshift.pipeline import forward_geocode
from gomoveshift.pipeline.gps_enrichment import (
    LANDMARK_NAMESAKE_KM,
    SHORT_PLACE_KM,
    _landmark_base_key,
    _make_short_ost_text_fn,
)
from gomoveshift.pipeline.title_builder import DominantLocation

# Taken at import, before conftest's autouse ``hermetic_forward_geocode`` stubs
# it per test; the parsing test below feeds it canned hits, never the network.
_REAL_PLACE_HITS = forward_geocode._nominatim_place_hits

# The clip's on-screen fixes (t, lat, lon): an inland road.
_TRIMMED = [
    (640.0, 51.5900, -9.0100),
    (660.0, 51.5910, -9.0080),
    (678.0, 51.5920, -9.0060),
]
_SHORT = SimpleNamespace(rank=6, start_sec=640.0, end_sec=678.0)
_ON_CLIP = (51.5915, -9.0072)  # 0.08 km from a fix
_BEACH_NEAR = (51.5835, -9.0010)  # 0.95 km: in sight on a map, not in the footage
_BEACH_AT = (51.5925, -9.0050)  # 0.09 km: the clip is at it
_BEACH_FAR = (51.5500, -8.9300)  # 7 km: too far to be read into the label


def _dom(name="Owenahincha"):
    return DominantLocation(county="County Cork", state=None, name=name)


def _run(hits, name="Owenahincha"):
    fn = _make_short_ost_text_fn(object(), poi_source=lambda _b: [], places_fn=lambda _q: hits)
    with patch("gomoveshift.pipeline.gps_enrichment.dominant_location", return_value=_dom(name)):
        return fn(_TRIMMED, _SHORT)


def test_galley_6_townland_on_the_clip_burns_the_county():
    """A townland is not a town: its name is the beach's name to a viewer."""
    hits = [
        ("Owenahincha", *_ON_CLIP, "place", "townland"),
        ("Owenahincha Beach", *_BEACH_NEAR, "natural", "beach"),
    ]
    assert _run(hits) == "County Cork"


def test_townland_alone_burns_the_county():
    assert _run([("Owenahincha", *_ON_CLIP, "place", "townland")]) == "County Cork"


@pytest.mark.parametrize("kind", ["locality", "isolated_dwelling", "farm", "county"])
def test_other_non_town_kinds_never_verify(kind):
    assert _run([("Owenahincha", *_ON_CLIP, "place", kind)]) == "County Cork"


def test_village_sharing_a_nearby_beach_name_burns_the_county():
    """Even a real village: the label reads as the beach the clip doesn't show."""
    hits = [
        ("Owenahincha", *_ON_CLIP, "place", "village"),
        ("Owenahincha Beach", *_BEACH_NEAR, "natural", "beach"),
    ]
    assert _run(hits) == "County Cork"


def test_galley_6_hamlet_right_on_the_road_still_burns_the_county():
    """The #728 reading of Galley #6: the hamlet sits 0.03 km from the clip.

    On the trace is not enough when a same-name beach is a kilometre off;
    viewers read the label as the beach.
    """
    hamlet = (51.5912, -9.0080)  # ~0.03 km from the 660 s fix
    hits = [
        ("Owenahincha", *hamlet, "place", "hamlet"),
        ("Owenahincha Beach", *_BEACH_NEAR, "natural", "beach"),
    ]
    assert _run(hits) == "County Cork"


def test_village_kept_when_the_clip_is_at_the_namesake_beach():
    hits = [
        ("Owenahincha", *_ON_CLIP, "place", "village"),
        ("Owenahincha Beach", *_BEACH_AT, "natural", "beach"),
    ]
    assert _run(hits) == "Owenahincha"


def test_village_kept_when_the_namesake_is_far_away():
    hits = [
        ("Owenahincha", *_ON_CLIP, "place", "village"),
        ("Owenahincha Beach", *_BEACH_FAR, "natural", "beach"),
    ]
    assert _run(hits) == "Owenahincha"


def test_village_on_the_clip_is_kept():
    assert _run([("Rosscarbery", *_ON_CLIP, "place", "village")], name="Rosscarbery") == (
        "Rosscarbery"
    )


@pytest.mark.parametrize("kind", ["city", "town", "village", "hamlet", "suburb"])
def test_every_town_kind_verifies(kind):
    assert _run([("Owenahincha", *_ON_CLIP, "place", kind)]) == "Owenahincha"


def test_boundary_town_verifies():
    """A town modelled only as a boundary carries its kind in addresstype."""
    assert _run([("Owenahincha", *_ON_CLIP, "boundary", "town")]) == "Owenahincha"


def test_a_head_or_island_namesake_counts_too():
    for landmark in [
        ("Galley Head", *_BEACH_NEAR, "natural", "cape"),
        ("Galley", *_BEACH_NEAR, "place", "island"),
    ]:
        assert _run([("Galley", *_ON_CLIP, "place", "village"), landmark], name="Galley") == (
            "County Cork"
        )


def test_an_unrelated_landmark_nearby_changes_nothing():
    hits = [
        ("Owenahincha", *_ON_CLIP, "place", "village"),
        ("Long Strand", *_BEACH_NEAR, "natural", "beach"),
    ]
    assert _run(hits) == "Owenahincha"


def test_limits_are_tight_for_a_short():
    assert SHORT_PLACE_KM <= 0.5
    assert LANDMARK_NAMESAKE_KM >= 5.0


def test_landmark_base_key_strips_landmark_words():
    assert _landmark_base_key("Owenahincha Beach") == "owenahincha"
    assert _landmark_base_key("Lough Hyne") == "hyne"
    assert _landmark_base_key("Galley Head") == "galley"


def test_place_hits_keep_class_and_kind(monkeypatch):
    monkeypatch.setattr(
        forward_geocode,
        "_nominatim_results",
        lambda _q, _limit: [
            {
                "class": "place",
                "type": "townland",
                "name": "Owenahincha",
                "lat": "51.6",
                "lon": "-9.0",
            },
            {
                "class": "natural",
                "type": "beach",
                "name": "Owenahincha Beach",
                "lat": "51.58",
                "lon": "-9.0",
            },
            {
                "class": "boundary",
                "type": "administrative",
                "addresstype": "town",
                "name": "Clon",
                "lat": "1",
                "lon": "2",
            },
            {
                "class": "place",
                "type": "village",
                "name": "",
                "display_name": "Rath, Cork",
                "lat": "3",
                "lon": "4",
            },
            {
                "class": "place",
                "type": "village",
                "name": "",
                "display_name": "",
                "lat": "3",
                "lon": "4",
            },
        ],
    )
    assert _REAL_PLACE_HITS("Owenahincha, County Cork") == [
        ("Owenahincha", 51.6, -9.0, "place", "townland"),
        ("Owenahincha Beach", 51.58, -9.0, "natural", "beach"),
        ("Clon", 1.0, 2.0, "boundary", "town"),
        ("Rath", 3.0, 4.0, "place", "village"),
    ]


def test_place_hits_failure_degrades_to_nothing(monkeypatch):
    def _boom(_q, **_kw):
        raise ValueError("malformed")

    monkeypatch.setattr(forward_geocode, "_nominatim_place_hits", _boom)
    assert forward_geocode.forward_geocode_place_hits("Owenahincha") == []
