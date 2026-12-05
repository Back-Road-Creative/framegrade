"""journal-day: each photo's place in the owner's order of sources (2026-12-05).

1. the GPX track (GPSLogger) at the photo's EXIF capture time; it wins over all else,
2. only with no track at that time, a voice note's recording time (flagged: may lag),
3. the Google route (EXIF from a Google Photos original, else a map pin),
4. the day's county.
The notes' text is never a source of time or place.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from gomoveshift.journal_day import build, gpx_drive, places
from gomoveshift.journal_day import gps as gp
from gomoveshift.journal_day import photos as ph
from gomoveshift.journal_day import track as tk
from tests.test_journal_day import _dms, _scene

FIXTURE = Path(__file__).parent / "fixtures" / "gpx" / "20261205.gpx"
T0 = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)  # the fixture's first point
PARK = (54.84, -8.45)  # the fixture's car park, near Narin (synthetic)
GAZ = "1\tNarin\tNarin\tAn Fhearthainn\t54.8400\t-8.4500\n2\tArdara\tArdara\t\t54.7660\t-8.4100\n"
NOTES = "# Day 20\n\nWe parked at Narin and walked the beach. Later, Ardara for tea."


def write_gpx(path: Path, points, version="1.1") -> Path:
    """A GPSLogger-shaped GPX file of ``(aware time, lat, lon)`` points."""
    ns = f"http://www.topografix.com/GPX/{version.replace('.', '/')}"
    rows = "".join(
        f'<trkpt lat="{lat:.6f}" lon="{lon:.6f}"><ele>5.0</ele>'
        f"<time>{t.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}</time></trkpt>"
        for t, lat, lon in points
    )
    path.write_text(
        f'<?xml version="1.0"?><gpx version="{version}" xmlns="{ns}"><trk><trkseg>'
        f"{rows}</trkseg></trk></gpx>",
        encoding="utf-8",
    )
    return path


def save_photo(
    path: Path, seed: int, taken: datetime, offset: str | None = None, gps=None, pixels=None
):
    exif = Image.Exif()
    exif[271], exif[272] = "samsung", "SM-S918B"
    exif.get_ifd(0x8769)[36867] = taken.strftime("%Y:%m:%d %H:%M:%S")
    if offset:
        exif.get_ifd(0x8769)[36881] = offset
    if gps is not None:
        exif.get_ifd(0x8825).update(
            {
                1: "N" if gps[0] >= 0 else "S",
                2: _dms(gps[0]),
                3: "E" if gps[1] >= 0 else "W",
                4: _dms(gps[1]),
            }
        )
    image = _scene(seed) if pixels is None else pixels
    Image.fromarray(image).save(path, "JPEG", quality=95, exif=exif)
    return path


def photo(tmp_path, name, local: datetime, offset="+00:00", gps=None, seed=1):
    return ph.measure(save_photo(tmp_path / name, seed, local, offset, gps))


@pytest.fixture
def day_track():
    track, warnings = tk.load_track([FIXTURE])
    assert warnings == []
    return track


# --- the thresholds are named and pinned ----------------------------------------


def test_the_matching_thresholds_are_named_constants():
    assert tk.MATCH_MAX_GAP_S == 600  # 10 minutes from the nearest point: no track
    assert tk.INTERPOLATE_MAX_SPAN_S == 300  # bracketing points 5 minutes apart at most
    assert tk.VOICE_MAX_GAP_S == 900


# --- reading GPX ----------------------------------------------------------------


def test_a_gpslogger_file_is_read_with_times_in_utc_and_elevation(day_track):
    assert len(day_track.points) == 80 and day_track.files == ("20261205.gpx",)
    first = day_track.points[0]
    assert first.time == T0 and first.time.tzinfo is not None
    assert first.ele == 20.0 and first.file == "20261205.gpx"
    assert [p.time for p in day_track.points] == sorted(p.time for p in day_track.points)


def test_bad_points_and_a_broken_file_are_left_out_with_a_warning(tmp_path):
    good = write_gpx(
        tmp_path / "a.gpx", [(T0, 54.8, -8.4), (T0 + timedelta(minutes=1), 54.8, -8.4)]
    )
    text = good.read_text().replace("<time>2026-12-05T10:01:00Z</time>", "<time>soon</time>")
    good.write_text(text)
    (tmp_path / "b.gpx").write_text("<gpx><trk>not closed")
    track, warnings = tk.load_track(tk.gpx_files(tmp_path))
    assert len(track.points) == 1 and track.files == ("a.gpx",)
    assert any("a.gpx: 1 point(s)" in w for w in warnings)
    assert any("b.gpx: unreadable" in w for w in warnings)


def test_several_overlapping_files_merge_in_time_order_first_file_wins(tmp_path):
    pts = [(T0 + timedelta(minutes=i), 54.84, -8.45 + i * 0.001) for i in range(10)]
    write_gpx(tmp_path / "20261205.gpx", pts[:7])
    # The second upload repeats 10:04..10:06 (one of them with a different fix) and goes on.
    later = [(t, lat + (0.01 if i == 5 else 0), lon) for i, (t, lat, lon) in enumerate(pts)]
    write_gpx(tmp_path / "20261205-2.gpx", later[4:], version="1.0")
    track, warnings = tk.load_track(tk.gpx_files(tmp_path))
    assert [p.time for p in track.points] == [t for t, _, _ in pts]
    # Files are taken by name: "20261205-2.gpx" sorts before "20261205.gpx".
    assert track.points[5].file == "20261205-2.gpx" and track.points[5].lat == 54.85
    assert any("3 point(s) repeated across files" in w for w in warnings)


# --- matching -------------------------------------------------------------------


def test_a_time_between_two_close_points_is_interpolated(day_track):
    hit = day_track.match(T0 + timedelta(minutes=30, seconds=30))  # walking out, j=10..11
    assert hit.how == "interpolated" and hit.gap_s == 30
    lon10 = day_track.points[30].lon
    lon11 = day_track.points[31].lon
    assert hit.lat == pytest.approx(PARK[0]) and hit.lon == pytest.approx((lon10 + lon11) / 2)


def test_a_point_on_the_second_is_that_point(day_track):
    hit = day_track.match(T0 + timedelta(minutes=5))
    assert (hit.lat, hit.lon, hit.how, hit.gap_s) == (
        day_track.points[5].lat,
        day_track.points[5].lon,
        "track point",
        0.0,
    )


def test_across_a_wide_gap_the_nearest_point_stands(tmp_path):
    track, _ = tk.load_track(
        [write_gpx(tmp_path / "g.gpx", [(T0, 54.0, -8.0), (T0 + timedelta(minutes=8), 55.0, -9.0)])]
    )
    near_first = track.match(T0 + timedelta(minutes=2))
    assert (near_first.lat, near_first.lon, near_first.how) == (54.0, -8.0, "nearest point")
    near_last = track.match(T0 + timedelta(minutes=7))
    assert (near_last.lat, near_last.lon) == (55.0, -9.0)


def test_farther_than_the_window_is_no_track(day_track):
    last = day_track.points[-1].time
    assert day_track.match(last + timedelta(seconds=tk.MATCH_MAX_GAP_S)) is not None
    assert day_track.match(last + timedelta(seconds=tk.MATCH_MAX_GAP_S + 1)) is None
    assert day_track.match(T0 - timedelta(hours=2)) is None


def test_a_naive_time_is_refused(day_track):
    with pytest.raises(ValueError, match="aware"):
        day_track.match(datetime(2026, 12, 5, 10, 30))


# --- time zones -----------------------------------------------------------------


def test_offset_time_original_puts_the_photo_on_the_utc_line(tmp_path, day_track):
    p = photo(tmp_path, "a.jpg", datetime(2026, 12, 5, 11, 30), offset="+01:00")
    utc, how = tk.photo_utc(p, None)
    assert utc == T0 + timedelta(minutes=30) and how == tk.TIME_OFFSET


def test_without_an_offset_the_days_zone_is_used_and_said(tmp_path):
    p = photo(tmp_path, "a.jpg", datetime(2026, 12, 5, 5, 30), offset=None)
    utc, how = tk.photo_utc(p, tk.zone_named("America/New_York"))
    assert utc == datetime(2026, 12, 5, 10, 30, tzinfo=timezone.utc) and how == tk.TIME_ZONE
    dublin, _ = tk.photo_utc(p, tk.zone_named("Europe/Dublin"))
    assert dublin == datetime(2026, 12, 5, 5, 30, tzinfo=timezone.utc)  # GMT in December


def test_with_no_offset_and_no_zone_nothing_is_guessed(tmp_path, day_track):
    p = photo(tmp_path, "a.jpg", datetime(2026, 12, 5, 10, 30), offset=None)
    assert tk.photo_utc(p, None) == (
        None,
        "no time zone (no OffsetTimeOriginal and no --time-zone)",
    )
    records = {}
    done = tk.place_photos([p], day_track, [], None, records)
    assert done.untimed == ["a.jpg"] and p.gps is None
    assert any("pass --time-zone" in w for w in done.warnings(day_track))


def test_an_unknown_zone_name_is_refused():
    with pytest.raises(ValueError, match="not a known IANA zone"):
        tk.zone_named("Europe/Narin")
    assert tk.zone_named("") is None


# --- the order of sources -------------------------------------------------------


def _voice(tmp_path, *notes) -> Path:
    path = tmp_path / tk.VOICE_NAME
    path.write_text(json.dumps({"schema": tk.VOICE_SCHEMA, "notes": list(notes)}))
    return path


def test_the_track_wins_over_a_google_fix_and_a_conflicting_voice_note(tmp_path, day_track):
    galway = (53.27, -9.05)
    p = photo(tmp_path, "a.jpg", datetime(2026, 12, 5, 10, 40), gps=galway)
    records, _ = gp.resolve([p], [], originals=gp.read_originals(tmp_path))
    assert p.gps_source == gp.EXIF
    voice, _ = tk.load_voice_notes(
        _voice(tmp_path, {"file": "Voice 001.m4a", "recorded_at": "2026-12-05T10:40:00+00:00",
                          "lat": 54.77, "lon": -8.41})
    )  # fmt: skip
    done = tk.place_photos([p], day_track, voice, None, records)
    assert done.by_track == ["a.jpg"] and done.by_voice == []
    assert p.gps_source == tk.GPX and p.gps == (day_track.points[40].lat, day_track.points[40].lon)
    record = records["a.jpg"]
    assert record["source"] == tk.GPX and record["track"] == {"how": "track point", "gap_s": 0.0}
    assert "the GPX track wins over the exif fix" in record["note"]


def test_with_no_track_at_that_time_a_voice_note_places_it_flagged(tmp_path, day_track):
    p = photo(tmp_path, "a.jpg", datetime(2026, 12, 5, 13, 0))  # an hour and a half after
    voice, warnings = tk.load_voice_notes(
        _voice(
            tmp_path,
            {"file": "Voice 002.m4a", "recorded_at": "2026-12-05T13:08:00+00:00",
             "lat": 54.766, "lon": -8.41},
            {"file": "Voice 003.m4a", "recorded_at": "2026-12-05T13:30:00+00:00",
             "lat": 55.0, "lon": -8.0},
        )
    )  # fmt: skip
    assert warnings == []
    records = {}
    done = tk.place_photos([p], day_track, voice, None, records)
    assert done.off_track == ["a.jpg"] and done.by_voice == ["a.jpg"]
    assert p.gps == (54.766, -8.41) and p.gps_source == tk.VOICE
    assert records["a.jpg"]["flag"] == tk.VOICE_FLAG
    assert records["a.jpg"]["voice_note"] == {"file": "Voice 002.m4a", "gap_s": 480.0}
    assert any(w.startswith(tk.VOICE_FLAG) for w in done.warnings(day_track))


def test_with_no_track_and_no_voice_note_the_google_route_stands(tmp_path, day_track):
    ardara = (54.766, -8.41)
    p = photo(tmp_path, "a.jpg", datetime(2026, 12, 5, 15, 0), gps=ardara)
    records, _ = gp.resolve([p], [], originals=gp.read_originals(tmp_path))
    done = tk.place_photos([p], day_track, [], None, records)
    assert done.off_track == ["a.jpg"] and p.gps_source == gp.EXIF
    assert records["a.jpg"]["source"] == gp.EXIF


def test_a_voice_note_without_coordinates_places_nothing(tmp_path):
    notes, warnings = tk.load_voice_notes(
        _voice(tmp_path, {"file": "Voice 004.m4a", "recorded_at": "2026-12-05T13:08:00+00:00"},
               {"file": "Voice 005.m4a", "recorded_at": "2026-12-05 13:08", "lat": 54, "lon": -8})
    )  # fmt: skip
    assert notes == []
    assert any("Voice 004.m4a" in w and "a time alone places nothing" in w for w in warnings)
    assert any("Voice 005.m4a" in w and "UTC offset" in w for w in warnings)
    (tmp_path / "bad.json").write_text("{}")
    with pytest.raises(ValueError, match="not a gms.voice_notes/v1"):
        tk.load_voice_notes(tmp_path / "bad.json")


def test_a_track_fix_outside_the_days_bounds_is_not_used(tmp_path, day_track):
    p = photo(tmp_path, "a.jpg", datetime(2026, 12, 5, 10, 40))
    done = tk.place_photos([p], day_track, [], None, {}, bounds=(51.0, -10.0, 52.0, -9.0))
    assert done.by_track == [] and p.gps is None


# --- the whole day --------------------------------------------------------------


def _day(tmp_path):
    folder = tmp_path / "photos"
    folder.mkdir()
    save_photo(folder / "A_walk.jpg", 1, datetime(2026, 12, 5, 10, 30), "+00:00")
    save_photo(folder / "B_walk.jpg", 2, datetime(2026, 12, 5, 10, 45), "+00:00")
    save_photo(folder / "C_drive.jpg", 3, datetime(2026, 12, 5, 11, 19), "+00:00")
    save_photo(folder / "D_late.jpg", 4, datetime(2026, 12, 5, 16, 0), "+00:00")
    gpx = tmp_path / "gpx"
    gpx.mkdir()
    (gpx / FIXTURE.name).write_bytes(FIXTURE.read_bytes())
    gaz = tmp_path / "IE.txt"
    gaz.write_text(GAZ, encoding="utf-8")
    return folder, gpx, gaz


def test_the_build_places_photos_from_the_track_and_names_them_by_coordinates(tmp_path):
    folder, gpx, gaz = _day(tmp_path)
    out = tmp_path / "out"
    hints = {"country": "Ireland", "region": "Donegal"}
    result = build.run(
        folder, NOTES, 20, out, "ireland-2026-11", gazetteer=gaz, hints=hints, gpx_dir=gpx,
        time_zone="Europe/Dublin",
    )  # fmt: skip
    assert result.errors == [], result.errors
    run = {p["id"]: p for p in json.loads((out / "run.json").read_text())["photos"]}
    # On the beach walk: the track puts them by Narin, so they take its name.
    for pid in ("A_walk.jpg", "B_walk.jpg"):
        assert run[pid]["gps_source"] == tk.GPX
        assert (run[pid]["place"], run[pid]["place_source"]) == ("Narin", places.BY_GPS)
    # Driving away south: the track's last point is within 4 km of Ardara.
    assert run["C_drive.jpg"]["gps_source"] == tk.GPX
    assert run["C_drive.jpg"]["place"] == "Ardara"
    # Hours after the track ended, with nothing else: the county floor, never "Ardara"
    # though the notes name it later in the day.
    assert run["D_late.jpg"]["gps_source"] == gp.NONE
    assert (run["D_late.jpg"]["place"], run["D_late.jpg"]["place_label"]) == (
        None,
        "County Donegal",
    )
    doc = json.loads((out / gp.RECORD_NAME).read_text())
    assert doc["gpx"] == ["20261205.gpx"]
    assert {r["file"]: r["time_from"] for r in doc["photos"]}["A_walk.jpg"] == tk.TIME_OFFSET
    assert any(w.startswith("GPX track (20261205.gpx): 3 photo(s)") for w in result.warnings)
    assert any("D_late.jpg more than 10 min from any track point" in w for w in result.warnings)


def test_no_gpx_folder_changes_nothing_for_a_day_without_a_track(tmp_path):
    folder, _, gaz = _day(tmp_path)
    out = tmp_path / "out"
    result = build.run(
        folder, NOTES, 20, out, "ireland-2026-11", gazetteer=gaz,
        hints={"country": "Ireland", "region": "Donegal"},
    )  # fmt: skip
    assert result.errors == [] and result.walks == []
    assert not (out / build.WALKS_NAME).exists()
    assert not any(w.startswith("GPX") for w in result.warnings)


def test_an_unknown_time_zone_blocks_the_day(tmp_path):
    folder, gpx, gaz = _day(tmp_path)
    result = build.run(
        folder, NOTES, 20, tmp_path / "out", "ireland-2026-11", gazetteer=gaz,
        hints={"country": "Ireland"}, gpx_dir=gpx, time_zone="Mars/Olympus",
    )  # fmt: skip
    assert any(e.startswith("--time-zone:") for e in result.errors)


# --- the Drive reader -----------------------------------------------------------


class FakeDrive:
    def __init__(self, files):
        self.files = files  # name -> (mod_time, text)
        self.read = []

    def list_entries(self, suffix):
        return [
            {"name": n, "mod_time": m}
            for n, (m, _) in sorted(self.files.items())
            if n.lower().endswith(suffix)
        ]

    def read_request(self, name):
        self.read.append(name)
        return self.files[name][1]


def test_drive_files_for_the_day_are_copied_and_others_left(tmp_path):
    text = FIXTURE.read_text()
    drive = FakeDrive(
        {
            "20261205.gpx": ("2026-12-05T18:00:00Z", text),
            "20261205093000.gpx": ("2026-12-05T09:40:00Z", text),
            "late-upload.gpx": ("2026-12-06T08:00:00Z", text),  # changed the day after
            "20261201.gpx": ("2026-12-01T20:00:00Z", text),
            "../escape.gpx": ("2026-12-05T10:00:00Z", text),
        }
    )
    paths, warnings = gpx_drive.fetch(drive, [datetime(2026, 12, 5).date()], tmp_path / "dl")
    assert sorted(p.name for p in paths) == [
        "20261205.gpx",
        "20261205093000.gpx",
        "late-upload.gpx",
    ]
    assert "20261201.gpx" not in drive.read
    assert any("'../escape.gpx' left out" in w for w in warnings)


def test_rclone_drive_lists_gpx_entries_read_only(tmp_path):
    from gomoveshift.publishing.day_reels import RcloneDrive

    seen = {}

    def runner(argv, env, **kw):
        seen["argv"], seen["scope"] = argv, env["RCLONE_CONFIG_GMSDAYREELS_SCOPE"]
        listing = [
            {"Name": "20261205.GPX", "ModTime": "2026-12-05T18:00:00Z", "IsDir": False},
            {"Name": "notes.json", "ModTime": "2026-12-05T18:00:00Z", "IsDir": False},
            {"Name": "old", "IsDir": True},
        ]
        return SimpleNamespace(returncode=0, stdout=json.dumps(listing), stderr="")

    token = json.dumps({"refresh_token": "test"})
    drive = RcloneDrive(folder_id="1AbCdEfGhIjKlMn", token=token, runner=runner)
    assert drive.list_entries(".gpx") == [
        {"name": "20261205.GPX", "mod_time": "2026-12-05T18:00:00Z"}
    ]
    assert seen["argv"][1] == "lsjson" and seen["scope"] == "drive.readonly"


def test_reel_only_places_its_stills_from_the_track_as_the_full_run_does(tmp_path):
    from gomoveshift.pipeline.photos import reel_plan as rp
    from tests.test_photo_reel import _landscape

    folder = tmp_path / "photos"
    folder.mkdir()
    for i, (name, minute) in enumerate((("A_walk.jpg", 30), ("D_late.jpg", 360))):
        save_photo(
            folder / name, i, datetime(2026, 12, 5, 10, 0) + timedelta(minutes=minute), "+00:00",
            pixels=_landscape(0.3 + 0.4 * i, h=1560, w=2100, seed=i),
        )  # fmt: skip
    gpx = tmp_path / "gpx"
    gpx.mkdir()
    (gpx / FIXTURE.name).write_bytes(FIXTURE.read_bytes())
    out = tmp_path / "out"
    result = build.plan_reel_only(
        folder, out, ["A_walk.jpg", "D_late.jpg"], keep_order=True, gpx_dir=gpx,
        time_zone="Europe/Dublin",
    )  # fmt: skip
    assert result.errors == [], result.errors
    stills = rp.load_plan(out / build.REEL_PLAN_NAME)["stills"]
    walk, late = (s.get("gps") for s in stills)
    assert walk["source"] == tk.GPX
    assert (walk["lat"], walk["lon"]) == pytest.approx(PARK, abs=0.03)
    assert late is None  # hours after the track: no fix, the county
    assert any("1 photo(s) placed from it" in w for w in result.warnings)


def test_reel_only_refuses_an_unknown_time_zone_like_the_full_run(tmp_path):
    folder, gpx, _ = _day(tmp_path)
    result = build.plan_reel_only(
        folder, tmp_path / "out", ["A_walk.jpg"], gpx_dir=gpx, time_zone="Mars/Olympus"
    )
    assert any(e.startswith("--time-zone:") for e in result.errors)
    assert not (tmp_path / "out" / build.REEL_PLAN_NAME).exists()


def test_the_cli_reel_only_passes_the_track_inputs(tmp_path, monkeypatch):
    from gomoveshift.cli.handlers import journal_day as jd
    from tests.test_day_reel_photo_plan import _reel_only_args

    folder, gpx, _ = _day(tmp_path)
    (folder / "notes.txt").write_text("A calm day.")
    out = tmp_path / "journal-day-10"
    out.mkdir()
    (out / "captions.json").write_text("{}")
    monkeypatch.setattr(
        "gomoveshift.cli.handlers.day_reels.local_inbox_dir", lambda: tmp_path / "inbox"
    )
    seen = {}

    def plan(*a, **kw):
        seen.update(kw)
        return build.Result(out=out, errors=["stop here"])

    monkeypatch.setattr(build, "plan_reel_only", plan)
    args = _reel_only_args(folder, gpx_dir=gpx, time_zone="Europe/Dublin")
    assert jd.cmd_journal_day(args) == 2
    assert seen["gpx_dir"] == gpx and seen["time_zone"] == "Europe/Dublin"
