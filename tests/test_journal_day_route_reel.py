"""journal-day --route-reel: the 9:16 Route Story map reel of the day's GPX."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from PIL import Image

from gomoveshift.journal_day import build, site
from gomoveshift.journal_day import photos as ph
from gomoveshift.journal_day import route_reel as rr
from gomoveshift.journal_day import track as tk
from tests.test_journal_day import _geonames_row
from tests.test_journal_day_track import FIXTURE, save_photo

AREA = "County Donegal, Ireland"
ZONES = ["54.8400,-8.4500,250"]  # the test's own stay zone, as config.yaml would give it
DAY = date(2026, 12, 5)
SKIP = ("bare.jpg", "late.jpg")


def _profile(tmp_path, bounds=(-8.6, 54.7, -8.3, 54.9), **extra) -> Path:
    for name in ("world.jpg", "donegal.jpg"):
        Image.new("RGB", (64, 32), (40, 80, 120)).save(tmp_path / name)
    data = {
        "national-raster": "world.jpg",
        "national-credit": "Test world imagery",
        "local-raster": "donegal.jpg",
        "local-credit": "Test Donegal imagery",
        "local-bounds": list(bounds),
        "photos-dir": "/somewhere/else",
        "privacy-zone": ["0,0,1"],
        **extra,
    }
    path = tmp_path / "donegal.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


@pytest.fixture
def day_track():
    track, _ = tk.load_track([FIXTURE])
    return track


def _photos(tmp_path, enhanced=True):
    folder = tmp_path / "photos"
    folder.mkdir()
    walk = save_photo(folder / "walk.jpg", 1, datetime(2026, 12, 5, 10, 30), "+00:00")
    bare = save_photo(folder / "bare.jpg", 2, datetime(2026, 12, 5, 10, 31))
    late = save_photo(folder / "late.jpg", 3, datetime(2026, 12, 5, 18, 0), "+00:00")
    made = []
    for p in (walk, bare, late):
        pixels = None
        if enhanced:
            pixels = tmp_path / "enhanced" / f"{p.stem}.abc123.jpg"
            pixels.parent.mkdir(exist_ok=True)
            Image.new("RGB", (40, 30), (200, 180, 90)).save(pixels)
        made.append(ph.measure(p, enhanced=pixels))
    return made


def _gazetteer(tmp_path) -> Path:
    """A slice of the IE dump around the fixture track: Ulster / County Donegal, two
    villages, a strand, a hill, a headland, and a church (not a label kind)."""
    gaz = tmp_path / "IE.txt"
    gaz.write_text(
        _geonames_row(1, "Ulster", 54.9, -7.5, "ADM1", "U", "")
        + _geonames_row(2, "County Donegal", 54.92, -8.0, "ADM2", "U", "06")
        + _geonames_row(3, "Ardara", 54.766, -8.41, "PPL", "U", "06")
        + _geonames_row(4, "Narin", 54.84, -8.45, "PPL", "U", "06")
        + _geonames_row(5, "Narin Strand", 54.836, -8.465, "BCH", "U", "06")
        + _geonames_row(6, "Crockuna", 54.79, -8.37, "HLL", "U", "06")
        + _geonames_row(7, "Dawros Head", 54.82, -8.56, "CAPE", "U", "06")
        + _geonames_row(8, "Saint Connell's Church", 54.795, -8.41, "CH", "U", "06"),
        encoding="utf-8",
    )
    return gaz


def _plan(tmp_path, day_track, **kw):
    if "profile_path" not in kw:
        kw["profile_path"] = _profile(tmp_path)
    if "photos" not in kw:
        kw["photos"] = _photos(tmp_path)
    if "gazetteer" not in kw:
        kw["gazetteer"] = _gazetteer(tmp_path)
    args = dict(
        out=tmp_path / "out", track=day_track, zone=timezone.utc, day=DAY,
        zones_config=ZONES, area=AREA,
    )  # fmt: skip
    args.update(kw)
    return rr.plan(**args)


def _flag(argv, flag):
    return [argv[i + 1] for i, a in enumerate(argv) if a == flag]


def test_the_length_is_clamped_to_what_every_platform_takes():
    assert rr.MAX_SECONDS == 90.0 and (rr.WIDTH, rr.HEIGHT) == (1080, 1920)
    assert rr.clamp_seconds(None) == (None, "")  # the day's own length, up to 90 s
    assert rr.clamp_seconds(200) == (90.0, "route reel: 200 s clamped to 90 s")
    assert rr.clamp_seconds(5)[0] == rr.MIN_SECONDS
    with pytest.raises(rr.RouteReelError, match="positive"):
        rr.clamp_seconds(0)


def test_the_social_preset_limit_and_day_reels_limit_allow_it():
    from gomoveshift.pipeline.route_story.presets import PRESETS
    from gomoveshift.publishing.day_reels import MAX_SHORT_SECONDS

    assert rr.MAX_SECONDS <= PRESETS[rr.PRESET].max_seconds <= MAX_SHORT_SECONDS
    assert (PRESETS[rr.PRESET].width, PRESETS[rr.PRESET].height) == (rr.WIDTH, rr.HEIGHT)


def test_privacy_zones_are_optional_but_checked():
    assert rr.privacy_zones([]) == [] and rr.privacy_zones(None) == []
    with pytest.raises(rr.RouteReelError, match="LAT,LON,RADIUS_M"):
        rr.privacy_zones(["54.84,-8.45"])
    with pytest.raises(rr.RouteReelError, match="out of range"):
        rr.privacy_zones(["54.84,-8.45,0"])


def test_no_raster_profile_is_a_missing_raster_for_the_area():
    with pytest.raises(rr.RouteReelError, match=f"missing raster for {AREA}: no Route Story"):
        rr.load_profile(None, AREA)


def test_a_raster_file_not_on_the_machine_is_named(tmp_path, day_track):
    profile = _profile(tmp_path)
    (tmp_path / "donegal.jpg").unlink()
    with pytest.raises(rr.RouteReelError, match=f"missing raster for {AREA}: .*donegal.jpg"):
        _plan(tmp_path, day_track, profile_path=profile)


def test_a_local_raster_that_does_not_cover_the_track_is_refused(tmp_path, day_track):
    profile = _profile(tmp_path, bounds=(-9.9, 51.5, -9.4, 51.8))  # West Cork
    with pytest.raises(rr.RouteReelError, match=f"missing raster for {AREA}: the local raster"):
        _plan(tmp_path, day_track, profile_path=profile)


def test_the_plan_renders_9_16_with_the_configured_zone_and_the_days_photos(tmp_path, day_track):
    plan = _plan(tmp_path, day_track, seconds=120, allow_photo_skip=SKIP)
    argv = plan.argv
    assert _flag(argv, "--preset") == ["social"]
    assert (_flag(argv, "--width"), _flag(argv, "--height")) == (["1080"], ["1920"])
    assert _flag(argv, "--target-seconds") == ["90.0"] and plan.seconds == 90.0
    # The config's zone replaces whatever the profile held; nothing hardcoded.
    assert _flag(argv, "--privacy-zone") == ZONES
    # Nothing is trimmed off the ends: a late-started walk keeps every metre.
    assert _flag(argv, "--trim-start-m") == _flag(argv, "--trim-end-m") == []
    assert "--fast-driving" in argv and "--every-photo" in argv
    assert _flag(argv, "--privacy-road") == []
    assert _flag(argv, "--recorded-on") == ["2026-12-05"]
    assert _flag(argv, "--photos-dir") == [str(tmp_path / "out" / rr.DIR_NAME / "photos")]
    assert _flag(argv, "--national-raster") == [str(tmp_path / "world.jpg")]
    i = argv.index("--local-bounds")
    assert argv[i + 1 : i + 5] == ["-8.6", "54.7", "-8.3", "54.9"]
    # Only the photo with its own offset, taken while the track ran, is staged.
    assert plan.photos == ["walk.jpg"]
    assert any("bare.jpg (no OffsetTimeOriginal)" in w for w in plan.warnings)
    assert any("late.jpg (taken more than 6 h outside the track)" in w for w in plan.warnings)
    assert "route reel: 120 s clamped to 90 s" in plan.warnings
    written, _ = tk.load_track([plan.gpx])
    assert len(written.points) == 80


def test_the_day_gpx_keeps_only_the_days_points_in_its_zone(tmp_path, day_track):
    path = tmp_path / "d.gpx"
    assert rr.write_day_gpx(day_track.points, tk.zone_named("Pacific/Kiritimati"), DAY, path) == 0
    assert rr.write_day_gpx(day_track.points, timezone.utc, DAY, path) == 80
    assert "+00:00</time>" in path.read_text()


def test_render_runs_the_renderer_and_refuses_a_missing_film(tmp_path, day_track):
    plan = _plan(tmp_path, day_track, allow_photo_skip=SKIP)
    seen = []

    def runner(argv):
        seen.append(argv)
        plan.output.write_bytes(b"film")
        return 0

    rr.render(plan, runner=runner)
    assert seen == [plan.argv]
    plan.output.unlink()
    with pytest.raises(rr.RouteReelError, match="no film"):
        rr.render(plan, runner=lambda argv: 0)
    with pytest.raises(rr.RouteReelError, match="ValueError: no zoned"):
        rr.render(plan, runner=lambda argv: (_ for _ in ()).throw(ValueError("no zoned")))


# --- the CLI ---------------------------------------------------------------------


def _cli_args(tmp_path, *extra):
    from gomoveshift.cli.parser import _build_parser

    return _build_parser().parse_args(
        ["journal-day", str(tmp_path / "p"), "--notes", "n.txt", "--day", "20",
         "--trip", "ireland-2026-11", *extra]
    )  # fmt: skip


def test_the_route_reel_is_off_unless_asked():
    from gomoveshift.cli.parser import _build_parser

    args = _build_parser().parse_args(["journal-day", "p", "--notes", "n.txt"])
    assert args.route_reel is False and args.gpx_dir is None and args.time_zone is None


def test_the_cli_refuses_a_route_reel_before_the_build_without_profile_or_gazetteer(tmp_path):
    from gomoveshift.cli.handlers import journal_day as jd

    args = _cli_args(tmp_path, "--route-reel", "--gpx-dir", str(FIXTURE.parent))
    config = SimpleNamespace(
        photos=SimpleNamespace(route_reel_privacy_zones=[], gpx_dir="", route_reel_profile="")
    )
    jd._track_inputs(args, config, tmp_path / "out")
    with pytest.raises(rr.RouteReelError, match="missing raster for"):
        jd._route_reel_inputs(args, config)
    config.photos.route_reel_profile = str(_profile(tmp_path))
    with pytest.raises(ValueError, match="photos.gazetteer"):
        jd._route_reel_inputs(args, config)
    args.gazetteer = _gazetteer(tmp_path)
    jd._route_reel_inputs(args, config)  # no zone needed: the day's ends are trimmed
    assert args.route_reel_zones == []


def test_the_gazetteer_comes_from_the_config_when_not_given(tmp_path, capsys):
    from gomoveshift.cli.handlers import journal_day as jd

    gaz = _gazetteer(tmp_path)
    args = _cli_args(tmp_path)
    jd._gazetteer_input(args, SimpleNamespace(photos=SimpleNamespace(gazetteer=str(gaz))))
    assert args.gazetteer == gaz and "(photos.gazetteer)" in capsys.readouterr().out
    given = _cli_args(tmp_path, "--gazetteer", str(gaz))
    jd._gazetteer_input(given, SimpleNamespace(photos=SimpleNamespace(gazetteer="/no/such.txt")))
    assert given.gazetteer == gaz
    missing = _cli_args(tmp_path)
    with pytest.raises(ValueError, match="not a file"):
        jd._gazetteer_input(missing, SimpleNamespace(photos=SimpleNamespace(gazetteer="/no.txt")))


def test_a_profile_folder_gives_the_day_the_smallest_profile_covering_its_track(
    tmp_path, day_track
):
    folder = tmp_path / "profiles"
    folder.mkdir()
    _profile(folder, bounds=(-11.0, 51.0, -5.0, 55.5)).rename(folder / "ireland.yaml")
    _profile(folder, bounds=(-9.9, 51.5, -9.4, 51.8)).rename(folder / "cork.yaml")
    _profile(folder, bounds=(-8.6, 54.7, -8.3, 54.9))  # donegal.yaml
    (folder / "README.md").write_text("not a profile", encoding="utf-8")
    photos = _photos(tmp_path)
    plan = _plan(tmp_path, day_track, profile_path=folder, photos=photos, allow_photo_skip=SKIP)
    i = plan.argv.index("--local-bounds")
    assert plan.argv[i + 1 : i + 5] == ["-8.6", "54.7", "-8.3", "54.9"]
    (folder / "donegal.yaml").unlink()
    (folder / "ireland.yaml").unlink()
    with pytest.raises(rr.RouteReelError, match=r"missing raster for .*no profile in"):
        _plan(tmp_path, day_track, profile_path=folder, photos=photos, allow_photo_skip=SKIP)
    empty = tmp_path / "none"
    empty.mkdir()
    with pytest.raises(rr.RouteReelError, match="no .yaml profile"):
        rr.profile_files(empty)


def test_the_gpx_folder_comes_from_the_config_when_not_given(tmp_path, capsys):
    from gomoveshift.cli.handlers import journal_day as jd

    args = _cli_args(tmp_path, "--time-zone", "Europe/Dublin")
    config = SimpleNamespace(photos=SimpleNamespace(gpx_dir=str(FIXTURE.parent)))
    jd._track_inputs(args, config, tmp_path / "out")
    assert args.gpx_dir == FIXTURE.parent and args.time_zone == "Europe/Dublin"
    assert "(photos.gpx_dir)" in capsys.readouterr().out
    opts = jd._build_options(args)
    assert opts["gpx_dir"] == FIXTURE.parent and opts["time_zone"] == "Europe/Dublin"


def test_the_trip_lists_own_zone_is_used_and_utc_default_is_not():
    trips = json.dumps(
        {"trips": [{"slug": "ireland-2026-11", "start": "2026-11-16", "timezone": "Europe/Dublin"},
                   {"slug": "usa", "start": "2026-01-01"}]}
    )  # fmt: skip
    assert site.trip_zone_name(trips, "ireland-2026-11") == "Europe/Dublin"
    assert site.trip_zone_name(trips, "usa") == ""


def test_apply_hands_the_route_reel_to_day_reels_as_its_own_reel(tmp_path, monkeypatch, capsys):
    from gomoveshift.cli.handlers import day_reels as dr_handler
    from tests.test_journal_day import _save_cli

    jd, args, out, result, _ = _save_cli(
        tmp_path,
        monkeypatch,
        ["--apply"],
        lambda kw: {"draft": kw["draft"], "was_public": False, "site_has_drafts": True},
    )
    (out / "run.json").write_text(
        json.dumps({"draft": {"country": "Ireland", "region": "Donegal"}})
    )
    film = tmp_path / "route-reel.mp4"
    film.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    route = SimpleNamespace(output=film, argv=["--recorded-on", "2026-12-05"])
    inbox = tmp_path / "reel-inbox"
    monkeypatch.setattr(dr_handler, "local_inbox_dir", lambda: inbox)
    assert jd._report(build, site, args, out, result, route=route) == 0
    request = json.loads((inbox / "ireland-2026-11-day12-route.json").read_text())
    assert request["video_file_id"] == "ireland-2026-11-day12-route"
    assert request["recording_date"] == "2026-12-05" and request["place"] == "County Donegal"
    assert (inbox / "ireland-2026-11-day12-route.mp4").read_bytes() == film.read_bytes()
    assert "route reel: handed to day-reels" in capsys.readouterr().out


def test_a_dry_run_hands_nothing_over(tmp_path, monkeypatch, capsys):
    from gomoveshift.cli.handlers import day_reels as dr_handler
    from tests.test_journal_day import _save_cli

    jd, args, out, result, calls = _save_cli(tmp_path, monkeypatch, [], lambda kw: {})
    inbox = tmp_path / "reel-inbox"
    monkeypatch.setattr(dr_handler, "local_inbox_dir", lambda: inbox)
    route = SimpleNamespace(output=tmp_path / "x.mp4", argv=[])
    assert jd._report(build, site, args, out, result, route=route) == 0
    assert calls == [] and not inbox.exists()
    assert "dry run: nothing published" in capsys.readouterr().out


def test_every_photo_pinned_or_refused(tmp_path, day_track):
    with pytest.raises(rr.RouteReelError) as err:
        _plan(tmp_path, day_track)
    msg = str(err.value)
    assert "bare.jpg (no OffsetTimeOriginal)" in msg
    assert "late.jpg (taken more than 6 h outside the track)" in msg
    assert "walk.jpg" not in msg and "--allow-photo-skip" in msg


def test_allow_photo_skip_is_per_photo_name(tmp_path, day_track):
    photos = _photos(tmp_path)
    with pytest.raises(rr.RouteReelError, match=r"late\.jpg"):
        _plan(tmp_path, day_track, photos=photos, allow_photo_skip=["bare.jpg"])
    plan = _plan(tmp_path, day_track, photos=photos, allow_photo_skip=list(SKIP))
    assert plan.photos == ["walk.jpg"]
    assert any("bare.jpg" in w and "late.jpg" in w for w in plan.warnings)


def test_the_cli_flag_repeats():
    from gomoveshift.cli.parser import _build_parser

    args = _build_parser().parse_args(
        [
            *("journal-day", "p", "--notes", "n.txt", "--day", "12"),
            *("--allow-photo-skip", "a.jpg", "--allow-photo-skip", "b.jpg"),
        ]
    )
    assert args.allow_photo_skip == ["a.jpg", "b.jpg"]


# --- every photo, place names, enhanced stills --------------------------------------


def test_the_film_shows_every_photo_enhanced_with_place_names(tmp_path, day_track):
    plan = _plan(tmp_path, day_track, allow_photo_skip=SKIP)
    argv = plan.argv
    assert "--every-photo" in argv
    assert _flag(argv, "--still-source") == ["pregraded"]
    pixels = Path(_flag(argv, "--pixels-dir")[0])
    assert [p.name for p in pixels.iterdir()] == ["walk.jpg.jpg"]
    captions = json.loads(Path(_flag(argv, "--photo-captions-json")[0]).read_text())
    assert captions == {"walk.jpg": "Near Narin, County Donegal"}  # 0.75 km from Narin
    labels = json.loads(Path(_flag(argv, "--labels-json")[0]).read_text())
    kinds = {item["name"]: item["kind"] for item in labels}
    assert kinds["Narin Strand"] == "beach" and kinds["Crockuna"] == "peak"
    assert kinds["Dawros Head"] == "headland" and kinds["Ardara"] == "village"
    assert "Saint Connell's Church" not in kinds and "County Donegal" not in kinds


def test_with_no_length_asked_the_day_decides_it_up_to_the_ceiling(tmp_path, day_track):
    plan = _plan(tmp_path, day_track, allow_photo_skip=SKIP)
    assert "--target-seconds" not in plan.argv and plan.seconds is None


def test_no_gazetteer_refuses_the_reel(tmp_path, day_track):
    with pytest.raises(rr.RouteReelError, match="--gazetteer"):
        _plan(tmp_path, day_track, allow_photo_skip=SKIP, gazetteer=None)


def test_a_photo_with_no_place_name_refuses_the_reel(tmp_path, day_track):
    far = tmp_path / "far.txt"
    far.write_text(_geonames_row(1, "Munster", 52.3, -8.6, "ADM1", "M", ""), encoding="utf-8")
    with pytest.raises(rr.RouteReelError, match=r"no place name for walk\.jpg"):
        _plan(tmp_path, day_track, allow_photo_skip=SKIP, gazetteer=far)


def test_a_photo_with_no_enhanced_file_refuses_the_reel(tmp_path, day_track):
    photos = _photos(tmp_path, enhanced=False)
    with pytest.raises(rr.RouteReelError, match="no enhanced file: walk.jpg"):
        _plan(tmp_path, day_track, photos=photos, allow_photo_skip=SKIP)


def test_stop_captions_name_the_feature_at_near_or_the_county(tmp_path):
    from gomoveshift.journal_day import route_labels as rl

    gaz = _gazetteer(tmp_path)
    assert rl.caption_at(gaz, (54.8401, -8.4501), "Ireland") == "Narin, County Donegal"
    assert rl.caption_at(gaz, (54.80, -8.40), "Ireland") == "Near Crockuna, County Donegal"
    assert rl.caption_at(gaz, (54.92, -8.20), "Ireland") == "County Donegal"
    assert rl.caption_at(gaz, (53.35, -6.26), "Ireland") == ""


def test_map_labels_are_the_same_every_run(tmp_path, day_track):
    from gomoveshift.journal_day import route_labels as rl

    gaz = _gazetteer(tmp_path)
    first = rl.map_labels(gaz, day_track.points)
    assert first == rl.map_labels(gaz, day_track.points)
    assert [x["name"] for x in first] == sorted((x["name"] for x in first), key=str.casefold)


def test_the_route_reel_runs_by_itself_when_a_raster_profile_is_set(tmp_path):
    from gomoveshift.cli.handlers import journal_day as jd

    config = SimpleNamespace(photos=SimpleNamespace(route_reel_profile="donegal.yaml"))
    args = _cli_args(tmp_path, "--gpx-dir", str(FIXTURE.parent))
    assert jd._route_reel_auto(args, config) is True
    args = _cli_args(tmp_path, "--gpx-dir", str(FIXTURE.parent), "--no-route-reel")
    assert jd._route_reel_auto(args, config) is False
    args = _cli_args(tmp_path)  # no GPX for the day
    assert jd._route_reel_auto(args, config) is False
    config.photos.route_reel_profile = ""
    args = _cli_args(tmp_path, "--gpx-dir", str(FIXTURE.parent))
    assert jd._route_reel_auto(args, config) is False


@pytest.mark.parametrize("where", ["inputs", "render"])
def test_a_refused_automatic_route_reel_keeps_the_day_and_fails_the_run(
    tmp_path, monkeypatch, capsys, where
):
    from gomoveshift.cli.handlers import journal_day as jd
    from gomoveshift.journal_day import transcripts

    args = _cli_args(tmp_path, "--out", str(tmp_path / "out"), "--no-used-ledger")
    built = []

    def refuse(*_a):
        raise ValueError("route reel: no place name for walk.jpg")

    monkeypatch.setattr(transcripts, "day_notes", lambda _p: ("notes", []))
    monkeypatch.setattr(jd, "_facts_path", lambda _a: None)
    monkeypatch.setattr(jd, "_trip_and_day", lambda _s, a: (a.trip, a.day, ""))
    monkeypatch.setattr(site, "journey_base_region", lambda *_a: ("", "none"))
    monkeypatch.setattr(jd, "_build_options", lambda _a: None)
    monkeypatch.setattr(jd, "_track_inputs", lambda *_a: None)
    monkeypatch.setattr(jd, "_route_reel_auto", lambda *_a: True)
    monkeypatch.setattr(
        jd, "_route_reel_inputs", refuse if where == "inputs" else (lambda *_a: None)
    )
    monkeypatch.setattr(jd, "_route_reel", lambda *_a: None)
    result = SimpleNamespace(walks=[], errors=[], draft="draft")
    monkeypatch.setattr(jd, "_build", lambda *a: built.append(a) or result)
    monkeypatch.setattr(jd, "_report", lambda *_a: 0)

    assert jd.cmd_journal_day(args, SimpleNamespace(photos=None)) == 4
    assert built, "the day still builds"
    out = capsys.readouterr().out
    assert "blocked: the route reel only; the day goes on" in out
    assert args.route_reel is (where == "render")


def _road(tmp_path, points, name="road.geojson") -> Path:
    """A GeoJSON road through ``points`` ((lat, lon) pairs), as privacy-road writes."""
    path = tmp_path / name
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {},
                        "geometry": {
                            "type": "LineString",
                            "coordinates": [[lon, lat] for lat, lon in points],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_a_privacy_road_reaches_the_film_and_keeps_place_names_off_it(tmp_path, day_track):
    start = day_track.points[0]
    road = _road(tmp_path, [(start.lat, start.lon - 0.01), (start.lat, start.lon + 0.01)])
    plan = _plan(tmp_path, day_track, allow_photo_skip=SKIP, roads_config=[f"{road},400"])
    assert _flag(plan.argv, "--privacy-road") == [f"{road},400"]
    shown = rr.outside_zones(day_track.points, [], [f"{road},400"])
    assert start not in shown and 0 < len(shown) < len(day_track.points)
    assert rr.outside_zones(day_track.points, [], []) == list(day_track.points)


def test_a_missing_or_empty_privacy_road_file_refuses_the_reel(tmp_path, day_track):
    with pytest.raises(rr.RouteReelError, match="privacy road file"):
        rr.privacy_roads([str(tmp_path / "nowhere.geojson")])
    empty = tmp_path / "empty.geojson"
    empty.write_text('{"type": "FeatureCollection", "features": []}', encoding="utf-8")
    with pytest.raises(rr.RouteReelError, match="no road geometry"):
        rr.privacy_roads([str(empty)])
    assert rr.privacy_roads([]) == []


def test_a_track_wholly_inside_a_privacy_road_is_refused(tmp_path, day_track):
    points = [(p.lat, p.lon) for p in day_track.points]
    road = _road(tmp_path, points)
    with pytest.raises(rr.RouteReelError, match="whole track is inside a privacy zone"):
        _plan(tmp_path, day_track, allow_photo_skip=SKIP, roads_config=[str(road)])


def test_a_photo_taken_within_6_h_of_the_track_plays_as_a_bookend(tmp_path, day_track):
    """Every photo: one taken after the track ended is staged (the film plays it
    as "After the trail"), not refused, and is not pinned or captioned."""
    photos = _photos(tmp_path)
    folder = tmp_path / "photos"
    after = save_photo(folder / "after.jpg", 4, datetime(2026, 12, 5, 13, 0), "+00:00")
    pixels = tmp_path / "enhanced" / "after.abc123.jpg"
    Image.new("RGB", (40, 30), (200, 180, 90)).save(pixels)
    photos.append(ph.measure(after, enhanced=pixels))
    plan = _plan(tmp_path, day_track, photos=photos, allow_photo_skip=SKIP)
    assert plan.photos == ["walk.jpg", "after.jpg"]
    captions = json.loads(
        (tmp_path / "out" / rr.DIR_NAME / rr.CAPTIONS_NAME).read_text(encoding="utf-8")
    )
    assert set(captions) == {"walk.jpg"}
