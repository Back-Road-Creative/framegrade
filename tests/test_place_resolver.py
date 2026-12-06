"""The shared place resolver (``gomoveshift.places``): county or finer for every fixture
point, deterministic, offline, and a reasoned ``PlaceUnknown`` where no county exists.

Every test is offline: the boundary files and the gazetteer are built in memory or read
from ``tests/fixtures/places`` (``_place_fixtures``), and a live geocoder, when one is
given at all, is a stub. The suite's socket guard (conftest) also refuses any real
network call, so a resolver that tried one fails here.
"""

from __future__ import annotations

import json
import math
import socket

import pytest
from _place_fixtures import (
    GAZETTEER_DIR,
    POINTS,
    FakeLive,
    NoNetwork,
    fixture_prover,
    fixture_resolver,
)

from gomoveshift.places import (
    NamedFeature,
    PlaceUnknown,
    ResolvedPlace,
    bracket_geocode_fn,
    resolver as resolver_mod,
)
from gomoveshift.places.boundaries import (
    default_region_sets,
    ireland_region_set,
    us_region_set,
)
from gomoveshift.places.cache import PlaceCache
from gomoveshift.places.gazetteer import gazetteer_files, load_gazetteer
from gomoveshift.places.geo import bearing_deg, compass, haversine_km, round_key, valid_point

#: The label each point with a county must get: county or finer, never a country.
EXPECTED = {
    "kerry_killarney": ("County Kerry", "Killarney, County Kerry"),
    "kerry_ring": ("County Kerry", "Waterville, County Kerry"),
    "donegal": ("County Donegal", "Donegal, County Donegal"),
    "mizen_head": ("County Cork", "County Cork"),
    "baltimore_ie": ("County Cork", "Baltimore, County Cork"),
    "cork_city": ("County Cork", "Cork, County Cork"),
    "baltimore_md": ("Baltimore city, MD", "Baltimore city, MD"),
    "ace_basin_colleton": ("Colleton County, SC", "Colleton County, SC"),
    "ace_basin_charleston": ("Charleston County, SC", "Charleston County, SC"),
    "mizen_shore_gap": ("County Cork", "County Cork"),
}
UNKNOWN = ("offshore_atlantic", "offshore_cork", "off_crookhaven")
COUNTRIES = {"Ireland", "United States", "IE", "US", "USA"}


@pytest.fixture
def resolver(tmp_path):
    return fixture_resolver(tmp_path, live=NoNetwork())


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_every_fixture_point_resolves_to_county_or_finer(resolver, name):
    place = resolver.resolve(*POINTS[name])
    county_label, label = EXPECTED[name]
    assert place.county_label == county_label
    assert place.label == label
    assert place.level in {"county", "locality"}
    assert place.label not in COUNTRIES, "a country alone is never a place label"
    assert place.county and place.county not in COUNTRIES


def test_kerry_points_are_county_kerry_from_the_official_polygon(resolver):
    for name in ("kerry_killarney", "kerry_ring"):
        place = resolver.resolve(*POINTS[name])
        assert place.county == "County Kerry"
        assert place.country == "Ireland" and place.country_code == "IE"
        assert place.basis == "official_polygon"
        assert place.sources == ("tailte2026-counties",)
        assert place.state is None


def test_ace_basin_resolves_to_its_south_carolina_counties(resolver):
    colleton = resolver.resolve(*POINTS["ace_basin_colleton"])
    charleston = resolver.resolve(*POINTS["ace_basin_charleston"])
    assert (colleton.county, colleton.state) == ("Colleton County", "South Carolina")
    assert (charleston.county, charleston.state) == ("Charleston County", "South Carolina")
    assert colleton.country_code == "US"
    route = [POINTS["ace_basin_colleton"], POINTS["ace_basin_charleston"]]
    assert resolver.route_label(route) == "Colleton County, SC to Charleston County, SC"
    assert resolver.route_label(list(reversed(route))) == (
        "Charleston County, SC to Colleton County, SC"
    )


def test_baltimore_is_the_irish_village_and_maryland_stays_maryland(resolver):
    ie = resolver.resolve(*POINTS["baltimore_ie"])
    md = resolver.resolve(*POINTS["baltimore_md"])
    assert (ie.locality, ie.county, ie.country) == ("Baltimore", "County Cork", "Ireland")
    assert md.country_code == "US" and md.state == "Maryland"


@pytest.mark.parametrize("name", UNKNOWN)
def test_points_with_no_county_raise_with_a_reason(tmp_path, name):
    with pytest.raises(PlaceUnknown) as info:
        fixture_resolver(tmp_path).resolve(*POINTS[name])
    exc = info.value
    assert exc.reason.startswith(("no county-or-finer place", "open water"))
    assert not exc.transient
    assert f"{POINTS[name][0]:.5f}" in str(exc)


def test_a_point_just_off_the_cliff_is_not_given_the_nearby_town_county(resolver):
    with pytest.raises(PlaceUnknown, match="open water") as info:
        resolver.resolve(*POINTS["off_crookhaven"])
    assert "County Cork" in info.value.reason  # the reason names what was near


def test_a_fix_within_the_shore_margin_keeps_its_county(resolver):
    place = resolver.resolve(*POINTS["mizen_shore_gap"])
    assert place.basis == "official_polygon_margin"


@pytest.mark.parametrize(
    "bad", [(float("nan"), 1.0), (91.0, 0.0), (0.0, 181.0), (0.0, 0.0), (None, None)]
)
def test_an_invalid_fix_raises(resolver, bad):
    with pytest.raises(PlaceUnknown, match="not a valid GPS fix"):
        resolver.resolve(*bad)


def test_resolution_is_deterministic_and_cached(tmp_path):
    first = fixture_resolver(tmp_path / "a")
    second = fixture_resolver(tmp_path / "b")
    a = [first.resolve(*POINTS[n]).to_dict() for n in sorted(EXPECTED)]
    b = [second.resolve(*POINTS[n]).to_dict() for n in sorted(EXPECTED)]
    assert a == b
    again = [first.resolve(*POINTS[n]).to_dict() for n in sorted(EXPECTED)]  # from cache
    assert again == a
    assert json.dumps(a, sort_keys=True) == json.dumps(again, sort_keys=True)


def test_the_cache_answers_without_any_source(tmp_path):
    warm = fixture_resolver(tmp_path)
    place = warm.resolve(*POINTS["kerry_ring"])
    cold = fixture_resolver(tmp_path)
    cold.region_sets, cold.gazetteer = warm.region_sets, warm.gazetteer
    cold._resolve_uncached = None  # a cache miss would crash here
    assert cold.resolve(*POINTS["kerry_ring"]) == place


def test_the_cache_is_keyed_by_data_version(tmp_path):
    cache = PlaceCache(tmp_path / "c")
    cache.put("place", 52.0, -9.5, "v1", {"county": "x"})
    assert cache.get("place", 52.0, -9.5, "v1") == {"county": "x"}
    assert cache.get("place", 52.0, -9.5, "v2") is None
    assert cache.get("place", 52.000004, -9.500004, "v1") == {"county": "x"}  # 5 dp key
    assert cache.get("place", 52.0001, -9.5, "v1") is None
    assert PlaceCache(None).get("place", 52.0, -9.5, "v1") is None
    PlaceCache(None).put("place", 52.0, -9.5, "v1", {})  # caches nothing, never raises


def test_a_definitive_unknown_is_cached_and_a_transient_one_is_not(tmp_path):
    r = fixture_resolver(tmp_path)
    with pytest.raises(PlaceUnknown):
        r.resolve(*POINTS["offshore_cork"])
    r._resolve_uncached = None
    with pytest.raises(PlaceUnknown, match="no county-or-finer"):
        r.resolve(*POINTS["offshore_cork"])  # answered from the cache
    flaky = fixture_resolver(tmp_path / "t", live=FakeLive({}, fail=True))
    with pytest.raises(PlaceUnknown) as info:
        flaky.resolve(*POINTS["offshore_atlantic"])
    assert info.value.transient
    assert "live geocoder failed" in info.value.reason
    assert flaky.cache.get("place", *POINTS["offshore_atlantic"], flaky.data_version) is None


def test_the_resolver_never_opens_a_socket(tmp_path, monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("the resolver opened a socket")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    r = fixture_resolver(tmp_path, live=NoNetwork())
    NoNetwork.calls = 0
    for name in EXPECTED:
        r.resolve(*POINTS[name])
    r.nearby_features([POINTS["kerry_killarney"]])
    assert NoNetwork.calls == 0, "an offline answer existed; the live geocoder was asked"


def test_live_is_only_the_last_source_and_needs_a_county(tmp_path):
    table = {
        (40.0, -100.0): {"county": "Lincoln County", "state": "Nebraska", "country": "United States", "country_code": "us"},
        (48.0, 2.0): {"country": "France"},
    }  # fmt: skip
    live = FakeLive(table)
    r = fixture_resolver(tmp_path, live=live)
    r.resolve(*POINTS["kerry_ring"])
    assert live.calls == []  # an official polygon answered
    place = r.resolve(40.0, -100.0)
    assert (place.county, place.state, place.basis) == ("Lincoln County", "Nebraska", "nominatim")
    assert place.label == "Lincoln County, NE"
    with pytest.raises(PlaceUnknown, match="live geocoder: no county"):
        r.resolve(48.0, 2.0)


def test_a_live_county_for_a_covered_coast_is_still_open_water(tmp_path):
    live = FakeLive({POINTS["offshore_cork"]: {"county": "County Cork", "country": "Ireland"}})
    r = fixture_resolver(tmp_path, live=live, gazetteer=False)
    with pytest.raises(PlaceUnknown, match="open water"):
        r.resolve(*POINTS["offshore_cork"])


def test_the_gazetteer_alone_names_a_county(tmp_path):
    r = fixture_resolver(tmp_path, boundaries=False)
    assert r.resolve(*POINTS["kerry_killarney"]).label == "Killarney, County Kerry"
    assert r.resolve(*POINTS["donegal"]).basis == "gazetteer"
    md = r.resolve(*POINTS["baltimore_md"])
    assert (md.county, md.state) == ("City of Baltimore", "Maryland")


def test_no_data_at_all_says_so(tmp_path):
    r = fixture_resolver(tmp_path, boundaries=False, gazetteer=False)
    with pytest.raises(PlaceUnknown) as info:
        r.resolve(*POINTS["kerry_killarney"])
    for note in ("gazetteer: none on disk", "live geocoder: not used", "official boundaries: none"):
        assert note in info.value.reason


def test_resolve_points_names_the_failing_point(resolver):
    pts = [POINTS["kerry_ring"], POINTS["offshore_atlantic"]]
    with pytest.raises(PlaceUnknown, match="^PlaceUnknown at .*point 1: "):
        resolver.resolve_points(pts)
    with pytest.raises(PlaceUnknown, match="no GPS points"):
        resolver.route_label([])
    assert resolver.resolve_or_none(*POINTS["offshore_atlantic"]) is None
    assert resolver.label(*POINTS["donegal"]) == "Donegal, County Donegal"


def test_points_come_in_every_shape_callers_use(resolver):
    class Fix:
        lat, lon = POINTS["kerry_ring"]

    shapes = [
        {"lat": POINTS["kerry_ring"][0], "lon": POINTS["kerry_ring"][1]},
        {"latitude": POINTS["cork_city"][0], "longitude": POINTS["cork_city"][1]},
        (12.0, *POINTS["cork_city"]),  # (t, lat, lon): gps_points_<date>.json rows
        Fix(),
    ]
    assert resolver.route_counties(shapes) == ["County Kerry", "County Cork"]
    assert resolver.route_label(shapes) == "County Kerry to County Cork"


def test_named_features_near_the_route_with_distance_and_bearing(resolver):
    feats = resolver.nearby_features([POINTS["kerry_killarney"], POINTS["kerry_ring"]])
    by_name = {f.name: f for f in feats}
    assert {"Lough Leane", "Carrauntoohil"} <= set(by_name)
    peak = by_name["Carrauntoohil"]
    assert peak.kind == "peak" and peak.elevation_m == 1038
    assert peak.label == f"Carrauntoohil ({peak.distance_km:.0f} km {peak.compass})"
    lat, lon = [POINTS["kerry_killarney"], POINTS["kerry_ring"]][peak.from_index]
    assert peak.distance_km == pytest.approx(haversine_km(lat, lon, peak.lat, peak.lon), abs=0.01)
    assert [f.distance_km for f in feats] == sorted(f.distance_km for f in feats)
    assert all(isinstance(f, NamedFeature) and f.kind != "town" for f in feats)
    mizen = resolver.nearby_features([POINTS["mizen_head"]], kinds=["headland", "beach"])
    assert [f.name for f in mizen][:2] == ["Mizen Head", "Barleycove Beach"]
    assert (
        resolver.nearby_features([POINTS["mizen_head"]], kinds=["beach"], limit=1)[0].kind
        == "beach"
    )
    small = resolver.nearby_features(
        [POINTS["kerry_killarney"]], radius_km={"peak": 1.0, "lake": 1.0}
    )
    assert "Carrauntoohil" not in {f.name for f in small}
    assert resolver.nearby_features([]) == []
    assert (
        fixture_resolver(resolver.cache.directory.parent / "n", gazetteer=False).nearby_features(
            [POINTS["mizen_head"]]
        )
        == []
    )


def test_features_are_deterministic(tmp_path):
    a = fixture_resolver(tmp_path / "a").nearby_features([POINTS["donegal"], POINTS["kerry_ring"]])
    b = fixture_resolver(tmp_path / "b").nearby_features([POINTS["donegal"], POINTS["kerry_ring"]])
    assert [f.to_dict() for f in a] == [f.to_dict() for f in b]


def test_a_resolved_place_round_trips(resolver):
    place = resolver.resolve(*POINTS["kerry_ring"])
    assert ResolvedPlace.from_dict(place.to_dict()) == place
    assert place.geocode_dict() == {
        "county": "County Kerry", "state": None, "country": "Ireland",
        "country_code": "ie", "town": "Waterville",
    }  # fmt: skip


def test_bracket_fixes_take_the_polygon_county_over_a_country_only_live_answer(
    tmp_path, monkeypatch
):
    # The Kerry fix-up job: Nominatim answered the fix with "Ireland" only, so the two
    # bracket fixes agreed only on the country. The official polygon names the county.
    monkeypatch.setattr(
        resolver_mod, "default_resolver", lambda live=None: fixture_resolver(tmp_path, live=live)
    )
    live = FakeLive({POINTS["kerry_ring"]: {"country": "Ireland", "country_code": "ie"}})
    geocode = bracket_geocode_fn(live)
    assert geocode(*POINTS["kerry_ring"])["county"] == "County Kerry"
    assert live.calls == []
    # a fix no offline source can place falls back to the live answer, exactly as before
    live.table = {POINTS["offshore_atlantic"]: {"county": "Somewhere", "country": "Nowhere"}}
    assert geocode(*POINTS["offshore_atlantic"]) == {"county": "Somewhere", "country": "Nowhere"}
    assert bracket_geocode_fn(None)(*POINTS["offshore_atlantic"]) is None


def test_the_bracket_route_names_county_kerry_from_two_kerry_fixes(tmp_path, monkeypatch):
    from gomoveshift.pipeline.bracket_route import common_region

    monkeypatch.setattr(
        resolver_mod, "default_resolver", lambda live=None: fixture_resolver(tmp_path, live=live)
    )
    geocode = bracket_geocode_fn(FakeLive({}, fail=True))
    before, after = geocode(*POINTS["kerry_killarney"]), geocode(*POINTS["kerry_ring"])
    level, label = common_region(before, after, ["county", "state", "country"], None)
    assert (level, label) == ("county", "County Kerry, Ireland")


def test_default_resolver_reads_only_what_is_on_disk(tmp_path, monkeypatch):
    monkeypatch.setenv("GMS_GAZETTEER_DIR", str(GAZETTEER_DIR))
    monkeypatch.setenv("GMS_PLACES_CACHE_DIR", str(tmp_path / "cache"))
    resolver_mod._REGION_SETS.clear()
    r = resolver_mod.default_resolver()
    assert r.region_sets == []  # nothing cached in the test home, and nothing is fetched
    assert resolver_mod.place_label(*POINTS["kerry_killarney"]) == "Killarney, County Kerry"
    assert resolver_mod.resolve_place(*POINTS["donegal"]).county == "County Donegal"
    assert resolver_mod.nearby_features([POINTS["mizen_head"]], kinds=["headland"])[0].name == (
        "Mizen Head"
    )
    ident = resolver_mod.data_identity()
    assert ident.startswith(f"places-v{resolver_mod.RESOLVER_VERSION}|")
    assert "geonames_fixture.txt:" in ident
    assert resolver_mod.data_identity() == ident


def test_data_identity_changes_with_the_data(tmp_path, monkeypatch):
    gz = tmp_path / "gz"
    gz.mkdir()
    monkeypatch.setenv("GMS_GAZETTEER_DIR", str(gz))
    empty = resolver_mod.data_identity()
    (gz / "IE.txt").write_text((GAZETTEER_DIR / "geonames_fixture.txt").read_text())
    (gz / "readme.txt").write_text("not data")
    assert resolver_mod.data_identity() != empty
    assert [p.name for p in gazetteer_files(gz)] == ["IE.txt"]


def test_boundary_sets_are_read_only_from_the_cache(tmp_path):
    from gomoveshift.pipeline.boundary_proof import CensusBoundaryProver

    empty = CensusBoundaryProver(cache_dir=tmp_path / "empty")
    assert ireland_region_set(empty) is None
    assert us_region_set(empty) is None
    assert default_region_sets(tmp_path / "empty") == []
    prover = fixture_prover(tmp_path / "b")
    ie, us = ireland_region_set(prover), us_region_set(prover)
    assert sorted(ie.counties()) == ["County Cork", "County Donegal", "County Kerry"]
    assert "Colleton County" in us.counties()
    assert ie.lookup(*POINTS["offshore_atlantic"]) is None
    assert not ie.in_bounds(*POINTS["ace_basin_colleton"])
    assert [s.name for s in default_region_sets(tmp_path / "b")] == []  # pins differ: refused


def test_geo_helpers():
    assert haversine_km(52.0, -9.5, 52.0, -9.5) == 0.0
    assert haversine_km(0, 0, 0, 1) == pytest.approx(111.19, abs=0.05)
    assert bearing_deg(0, 0, 1, 0) == pytest.approx(0.0, abs=1e-6)
    assert bearing_deg(0, 0, 0, 1) == pytest.approx(90.0, abs=1e-6)
    assert [compass(b) for b in (0, 45, 90, 180, 270, 359)] == ["N", "NE", "E", "S", "W", "N"]
    assert round_key(52.123456789, -9.1) == (52.12346, -9.1)
    assert valid_point(52, -9) and not valid_point(math.inf, 0) and not valid_point("x", 1)


def test_the_gazetteer_keeps_only_places_and_features():
    gz = load_gazetteer(GAZETTEER_DIR)
    codes = {r.code for r in gz.rows}
    assert "CH" not in codes and "STM" not in codes  # a church and a stream are not listed
    assert gz.version.startswith("geonames:")
    assert load_gazetteer(GAZETTEER_DIR) is gz  # parsed once
    assert load_gazetteer(GAZETTEER_DIR / "missing") is None
