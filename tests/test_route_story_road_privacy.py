"""Road privacy zones, fast driving and the one-time road fetch.

The gate tests are the mechanical promise of docs/pipeline/197: after the
film's masking, no point the map draws (smoothed line included) lies within a
road zone, and a walk that starts away from home loses nothing.
"""

from __future__ import annotations

import json
import math
import stat

import pytest

from gomoveshift.pipeline.route_story import road_geometry
from gomoveshift.pipeline.route_story.assembly import (
    DRIVE_MAX_FILM_SHARE,
    DRIVE_SPAN_FILM_SECONDS,
    RouteClock,
    plan_map_legs,
    plan_map_pacing,
)
from gomoveshift.pipeline.route_story.driving import (
    DRIVE_MIN_SECONDS,
    drive_spans,
    in_spans,
)
from gomoveshift.pipeline.route_story.film import (
    DISPLAY_SMOOTHING_MAX_SHIFT_M,
    clean_display_segments,
    drawn_segments,
)
from gomoveshift.pipeline.route_story.metrics import EARTH_RADIUS_M, RoutePoint
from gomoveshift.pipeline.route_story.route_privacy import (
    RoadZone,
    RouteTrimError,
    load_road_zone,
    mask_zones,
    parse_road_spec,
)
from route_story_fixtures import points

ROAD_LAT = 10.0
ROAD = ((ROAD_LAT, 20.00), (ROAD_LAT, 20.02), (ROAD_LAT + 0.01, 20.03))  # an L-ish road
_M_PER_DEG_LAT = math.degrees(1 / EARTH_RADIUS_M) ** -1


def _road_zone(buffer_m: float = 1000.0) -> RoadZone:
    return RoadZone((ROAD,), buffer_m=buffer_m)


def _north(lat: float, metres: float) -> float:
    return lat + metres / _M_PER_DEG_LAT


def _walk(start_lat: float, start_lon: float, n: int, *, speed: float = 1.3, dt: float = 2.0):
    return points(n, speed_mps=speed, dt=dt, start_lat=start_lat, start_lon=start_lon)


def _geojson(tmp_path, geometry, name="road.geojson"):
    path = tmp_path / name
    path.write_text(json.dumps({"type": "Feature", "properties": {}, "geometry": geometry}))
    return path


# --- RoadZone -------------------------------------------------------------


def test_road_zone_hides_points_beside_the_middle_of_a_segment_not_only_its_ends():
    zone = _road_zone()
    assert zone.contains(_north(ROAD_LAT, 990.0), 20.01)
    assert not zone.contains(_north(ROAD_LAT, 1010.0), 20.01)
    assert zone.contains(_north(ROAD_LAT, 1010.0), 20.01, margin_m=20.0)


def test_road_zone_follows_the_road_round_its_bend():
    zone = _road_zone()
    assert zone.contains(ROAD_LAT + 0.005, 20.025)
    assert not zone.contains(ROAD_LAT + 0.03, 20.05)


@pytest.mark.parametrize(
    "geometry",
    [
        {"type": "LineString", "coordinates": [[20.0, 10.0], [20.02, 10.0]]},
        {"type": "MultiLineString", "coordinates": [[[20.0, 10.0], [20.02, 10.0]]]},
        {
            "type": "GeometryCollection",
            "geometries": [{"type": "LineString", "coordinates": [[20.0, 10.0], [20.02, 10.0]]}],
        },
    ],
)
def test_load_road_zone_reads_each_line_shape_as_lon_lat(tmp_path, geometry):
    zone = load_road_zone(_geojson(tmp_path, geometry))
    assert zone.buffer_m == 1000.0
    assert zone.contains(10.0, 20.01)
    assert not zone.contains(20.01, 10.0)  # coordinates were not read lat-first


def test_load_road_zone_refuses_a_missing_or_lineless_file(tmp_path):
    with pytest.raises(ValueError, match="privacy road file"):
        load_road_zone(tmp_path / "absent.geojson")
    empty = tmp_path / "empty.geojson"
    empty.write_text(json.dumps({"type": "FeatureCollection", "features": []}))
    with pytest.raises(ValueError, match="no road geometry"):
        load_road_zone(empty)


def test_road_spec_takes_an_optional_buffer(tmp_path):
    assert parse_road_spec("/x/road.geojson") == (
        parse_road_spec("/x/road.geojson")[0],
        1000.0,
    )
    path, buffer_m = parse_road_spec("/x/road.geojson,1500")
    assert str(path) == "/x/road.geojson" and buffer_m == 1500.0
    with pytest.raises(ValueError):
        parse_road_spec("/x/road.geojson,-5")


def test_road_zone_refuses_a_nonpositive_buffer_or_no_geometry():
    with pytest.raises(ValueError):
        RoadZone((ROAD,), buffer_m=0)
    with pytest.raises(ValueError):
        RoadZone(())


# --- The gate: nothing drawn inside a zone; nothing trimmed away from home --


def _assert_nothing_drawn_inside(segments, zone):
    cleaned, smoothed = drawn_segments(segments, smooth=True)
    assert smoothed is not None
    for drawn in (cleaned, smoothed.segments):
        for segment in drawn:
            for first, second in zip(segment, segment[1:]):
                for k in range(5):  # the drawn line between fixes, not just the fixes
                    lat = first.latitude + (second.latitude - first.latitude) * k / 4
                    lon = first.longitude + (second.longitude - first.longitude) * k / 4
                    assert not zone.contains(lat, lon), (lat, lon)


def test_a_walk_starting_on_the_road_shows_nothing_within_the_buffer():
    zone = _road_zone()
    walk = _walk(ROAD_LAT, 20.01, 1500)  # leaves from the road, walks ~3.9 km north
    result = mask_zones([walk], [zone], margin_m=DISPLAY_SMOOTHING_MAX_SHIFT_M)
    assert result.removed_points > 0
    _assert_nothing_drawn_inside(result.segments, zone)


def test_a_walk_crossing_the_road_and_a_side_road_shows_nothing_within_the_buffer():
    zone = _road_zone()
    south = _north(ROAD_LAT, -2500.0)
    walk = _walk(south, 20.015, 2200)  # crosses the road zone mid-walk
    result = mask_zones([walk], [zone], margin_m=DISPLAY_SMOOTHING_MAX_SHIFT_M)
    assert len(result.segments) == 2  # a real gap, never bridged
    _assert_nothing_drawn_inside(result.segments, zone)


def test_sparse_fixes_either_side_of_the_zone_never_draw_a_line_through_it():
    zone = _road_zone()
    south = _north(ROAD_LAT, -1100.0)
    sparse = points(4, speed_mps=40.0, dt=55.0, start_lat=south, start_lon=20.01)  # 2.2 km jumps
    assert not any(zone.contains(p.latitude, p.longitude) for p in sparse[:1])
    result = mask_zones([sparse, _walk(_north(ROAD_LAT, 5000.0), 20.0, 50)], [zone])
    for segment in result.segments:
        for first, second in zip(segment, segment[1:]):
            for k in range(1, 50):
                lat = first.latitude + (second.latitude - first.latitude) * k / 50
                lon = first.longitude + (second.longitude - first.longitude) * k / 50
                assert not zone.contains(lat, lon)


def test_a_walk_away_from_home_is_never_trimmed():
    zone = _road_zone()
    far = _north(ROAD_LAT, 3000.0)
    walk = _walk(far, 20.01, 1200)
    result = mask_zones([walk], [zone], margin_m=DISPLAY_SMOOTHING_MAX_SHIFT_M)
    assert result.removed_points == 0
    assert [list(s) for s in result.segments] == [walk]


def test_a_track_wholly_inside_the_zone_is_refused():
    with pytest.raises(RouteTrimError):
        mask_zones([_walk(ROAD_LAT, 20.01, 50)], [_road_zone()])


# --- Driving ----------------------------------------------------------------


def _drive_then_walk():
    drive = points(300, speed_mps=20.0, dt=1.0)  # five minutes at 72 km/h
    walk = points(1800, speed_mps=1.2, dt=2.0, start_time=300.0, start_lat=drive[-1].latitude)
    return [drive + walk[1:]]


def test_a_walk_has_no_driving():
    assert drive_spans([points(2000, speed_mps=1.4, dt=2.0)]) == []


def test_a_drive_to_the_trailhead_is_found():
    spans = drive_spans(_drive_then_walk())
    assert len(spans) == 1
    start, end = spans[0]
    assert start == 0.0 and 290.0 <= end <= 300.0


def test_a_short_fast_burst_is_not_a_drive():
    burst = points(30, speed_mps=8.0, dt=1.0)  # a 30 s downhill run
    assert drive_spans([burst]) == []
    assert DRIVE_MIN_SECONDS > 30


def test_a_traffic_stop_does_not_split_a_drive():
    first = points(120, speed_mps=15.0, dt=1.0)
    stop = points(30, speed_mps=0.0, dt=1.0, start_time=120.0, start_lat=first[-1].latitude)
    second = points(120, speed_mps=15.0, dt=1.0, start_time=150.0, start_lat=stop[-1].latitude)
    spans = drive_spans([first + stop[1:] + second[1:]])
    assert len(spans) == 1 and spans[0][1] - spans[0][0] > 250


def test_a_gps_spike_ends_a_drive():
    drive = points(120, speed_mps=15.0, dt=1.0)
    spike = RoutePoint(121.0, drive[-1].latitude + 0.05, 0.0)  # ~5.5 km in a second
    assert drive_spans([drive + [spike]]) == [(0.0, 119.0)]


def test_drive_edges_are_drawn_only_inside_drive_spans():
    track = _drive_then_walk()
    spans = drive_spans(track)
    walk_only = clean_display_segments(track, max_speed_mps=3.5, max_gap_s=90.0)
    with_drive = clean_display_segments(track, max_speed_mps=3.5, max_gap_s=90.0, drive_spans=spans)
    assert walk_only[0][0].time_s >= 290.0  # the drive is dropped without the flag
    assert with_drive[0][0].time_s == 0.0
    assert in_spans(10.0, 11.0, spans) and not in_spans(400.0, 402.0, spans)


# --- Pacing -----------------------------------------------------------------


@pytest.mark.parametrize(
    "legs", [[(0.0, 600.0)], [(0.0, 1800.0), (1800.0, 7200.0)], [(0.0, 0.0), (0.0, 50.0)]]
)
def test_pacing_without_drives_is_unchanged(legs):
    pacing = plan_map_pacing(legs, 30)
    assert (pacing.factor, pacing.frame_counts) == plan_map_legs(legs, 30)
    assert pacing.clock == RouteClock()
    assert pacing.drive_film_seconds == ()


def test_a_long_drive_takes_about_three_seconds_and_the_walk_keeps_its_pace():
    legs = [(0.0, 1800.0), (1800.0, 7200.0)]
    pacing = plan_map_pacing(legs, 30, map_seconds=40.0, drive_spans=[(0.0, 1800.0)])
    assert pacing.drive_film_seconds == pytest.approx((DRIVE_SPAN_FILM_SECONDS,))
    assert pacing.frame_counts[0] == round(DRIVE_SPAN_FILM_SECONDS * 30)
    assert sum(pacing.frame_counts) == pytest.approx(40 * 30, abs=2)
    assert pacing.factor == pytest.approx(5400.0 / (40.0 - DRIVE_SPAN_FILM_SECONDS))


def test_many_drives_never_take_more_than_their_share_of_the_map():
    drives = [(i * 1000.0, i * 1000.0 + 600.0) for i in range(10)]
    pacing = plan_map_pacing([(0.0, 10000.0)], 30, map_seconds=20.0, drive_spans=drives)
    assert sum(pacing.drive_film_seconds) <= DRIVE_MAX_FILM_SHARE * 20.0 + 1e-6


def test_the_clock_round_trips_and_runs_forward():
    clock = RouteClock(((100.0, 400.0, 0.1), (900.0, 1000.0, 0.5)))
    for t in (0.0, 50.0, 100.0, 250.0, 400.0, 650.0, 950.0, 1200.0):
        assert clock.unwarp(clock.warped(t)) == pytest.approx(t)
    values = [clock.warped(t) for t in range(0, 1300, 10)]
    assert values == sorted(values)
    assert clock.seconds(100.0, 400.0) == pytest.approx(30.0)


# --- The one-time road fetch -------------------------------------------------


def _answer(*ways):
    return {
        "elements": [
            {"type": "way", "geometry": [{"lat": lat, "lon": lon} for lat, lon in way]}
            for way in ways
        ]
        + [{"type": "node", "lat": 1.0, "lon": 1.0}]
    }


def test_query_by_town_and_region_escapes_names():
    query = road_geometry.build_road_query('Oak "Ridge" Rd', town="Elm", region="State X")
    assert '"name"="Oak \\"Ridge\\" Rd"' in query
    assert 'area["name"="State X"]["admin_level"="4"]->.s;' in query
    assert 'node["place"]["name"="Elm"](area.s)->.t;' in query
    assert "(around.t:15000);out geom;" in query


def test_query_by_point():
    query = road_geometry.build_road_query("Oak Rd", near=(35.1, -83.4), within_m=3000)
    assert "(around:3000,35.100000,-83.400000);out geom;" in query


@pytest.mark.parametrize("kwargs", [{}, {"near": (95.0, 0.0)}, {"town": "Elm", "within_m": 0}])
def test_query_refuses_without_a_place_or_with_a_bad_one(kwargs):
    with pytest.raises(road_geometry.RoadGeometryError):
        road_geometry.build_road_query("Oak Rd", **kwargs)


def test_answer_becomes_name_free_lon_lat_lines():
    payload = road_geometry.road_geojson(_answer(ROAD[:2], ROAD[1:]))
    feature = payload["features"][0]
    assert feature["properties"] == {}
    assert feature["geometry"]["coordinates"][0][0] == [20.00, 10.0]
    assert "name" not in json.dumps(payload)


def test_answer_with_no_road_or_two_far_apart_roads_is_refused():
    with pytest.raises(road_geometry.RoadGeometryError, match="no road"):
        road_geometry.road_geojson({"elements": []})
    with pytest.raises(road_geometry.RoadGeometryError, match="--near"):
        road_geometry.road_geojson(_answer(ROAD, ((11.0, 21.0), (11.0, 21.01))))


def test_fetch_writes_a_private_file_the_film_can_load(tmp_path):
    out = tmp_path / "zones" / "home-road.geojson"
    seen = []

    def post(query):
        seen.append(query)
        return _answer(ROAD)

    counts = road_geometry.fetch_road("Oak Rd", out, post=post, near=(10.0, 20.0))
    assert counts == {"ways": 1, "vertices": 3}
    assert len(seen) == 1
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    assert "Oak" not in out.read_text()
    assert load_road_zone(out).contains(10.0, 20.01)


def test_cli_prints_the_file_and_counts_never_the_road(tmp_path, capsys, monkeypatch):
    from gomoveshift.cli import _COMMAND_MAP, _build_parser
    from gomoveshift.cli.handlers import privacy_road

    monkeypatch.setattr(privacy_road, "post_overpass_query", lambda query: _answer(ROAD))
    out = tmp_path / "road.geojson"
    args = _build_parser().parse_args(
        ["privacy-road", "--road", "Secret Lane", "--out", str(out), "--near", "10.0,20.0"]
    )
    assert _COMMAND_MAP["privacy-road"](args, None) == 0
    printed = capsys.readouterr()
    assert str(out) in printed.out and "Secret" not in printed.out + printed.err


def test_cli_refuses_with_no_road_found(tmp_path, capsys, monkeypatch):
    from gomoveshift.cli import _COMMAND_MAP, _build_parser
    from gomoveshift.cli.handlers import privacy_road

    monkeypatch.setattr(privacy_road, "post_overpass_query", lambda query: {"elements": []})
    args = _build_parser().parse_args(
        [
            "privacy-road",
            "--road",
            "Secret Lane",
            "--out",
            str(tmp_path / "r.geojson"),
            "--town",
            "Elm",
            "--region",
            "State X",
        ]
    )
    assert _COMMAND_MAP["privacy-road"](args, None) == 1
    printed = capsys.readouterr()
    assert "no road" in printed.err and "Secret" not in printed.err
