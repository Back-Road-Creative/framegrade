"""journal-day before the Approve: placement that always works (notes + time order +
county), GPS that only refines it (EXIF from the originals, else a map-pin sidecar),
the not-the-original check, and the picks recorded with their rule."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image

from gomoveshift.journal_day import build, places
from gomoveshift.journal_day import gps as gp
from gomoveshift.journal_day import photos as ph
from tests.test_journal_day import _dms, _scene

KILCROHANE = (51.5786, -9.7044)
BANTRY = (51.6801, -9.4526)
GAZ = (
    "1\tKilcrohane\tKilcrohane\tCill Chrócháin\t51.5786\t-9.7044\n"
    "2\tBantry\tBantry\t\t51.6801\t-9.4526\n"
)
NOTES = "# Day 12\n\nFrom Kilcrohane along the shore.\n\nThen on to Bantry for tea."
T0 = datetime(2025, 9, 20, 10, 0)


def _save(path: Path, seed: int, taken=None, gps=None, camera=True) -> Path:
    exif = Image.Exif()
    if camera:
        exif[271], exif[272] = "Google", "Pixel 8"
    if taken:
        exif[306] = taken.strftime("%Y:%m:%d %H:%M:%S")
    if gps is not None:
        exif.get_ifd(0x8825).update(
            {
                1: "N" if gps[0] >= 0 else "S",
                2: _dms(gps[0]),
                3: "E" if gps[1] >= 0 else "W",
                4: _dms(gps[1]),
            }
        )
    Image.fromarray(_scene(seed)).save(path, "JPEG", quality=95, exif=exif)
    return path


def _photo(tmp_path, name, minutes, gps=None, camera=True):
    path = _save(tmp_path / name, minutes, T0 + timedelta(minutes=minutes), gps, camera)
    return ph.measure(path)


def _sidecar(path: Path, *entries) -> Path:
    path.write_text(json.dumps({"schema": gp.SIDECAR_SCHEMA, "photos": list(entries)}))
    return path


def _pin(lat, lon, **kw):
    return {"lat": lat, "lon": lon, "source": gp.PIN, "read_at": "2025-09-20T21:00:00+01:00", **kw}


@pytest.fixture
def gaz(tmp_path):
    path = tmp_path / "IE.txt"
    path.write_text(GAZ, encoding="utf-8")
    return path


# --- the base: notes + time order, always ----------------------------------------


def test_base_places_photos_in_time_order_under_the_notes_places(tmp_path, gaz):
    shots = [_photo(tmp_path, f"IMG_{m}.jpg", m) for m in (40, 0, 30, 10)]
    note_places = places.places_in_notes(gaz, NOTES)
    assert places.notes_order(note_places) == ["Kilcrohane", "Bantry"]
    places.base_assign(shots, note_places)
    got = {p.id: p.place for p in shots}
    # Earliest half under the first place the notes name, the rest under the next.
    assert got == {
        "IMG_0.jpg": "Kilcrohane",
        "IMG_10.jpg": "Kilcrohane",
        "IMG_30.jpg": "Bantry",
        "IMG_40.jpg": "Bantry",
    }
    assert {p.place_source for p in shots} == {places.BY_NOTES}


def test_base_places_nothing_when_the_notes_name_no_place(tmp_path, gaz):
    shots = [_photo(tmp_path, "IMG_0.jpg", 0)]
    places.base_assign(shots, places.places_in_notes(gaz, "# Day 3\n\nA wet day indoors."))
    assert shots[0].place is None and shots[0].place_source == ""


def test_gps_refines_the_base_and_a_far_fix_drops_the_named_place(tmp_path, gaz):
    near = _photo(tmp_path, "IMG_0.jpg", 0, gps=BANTRY)  # base says Kilcrohane
    far = _photo(tmp_path, "IMG_10.jpg", 10, gps=(53.27, -9.05))  # Galway: neither place
    plain = _photo(tmp_path, "IMG_30.jpg", 30)
    note_places = places.places_in_notes(gaz, NOTES)
    places.base_assign([near, far, plain], note_places)
    places.assign([near, far, plain], note_places)
    assert (near.place, near.place_source) == ("Bantry", places.BY_GPS)
    assert (far.place, far.place_source) == (None, places.GPS_FAR)
    assert (plain.place, plain.place_source) == ("Bantry", places.BY_NOTES)


# --- GPS from either source -----------------------------------------------------


def test_exif_gps_is_used_and_wins_over_the_sidecar(tmp_path):
    shot = _photo(tmp_path, "IMG_0.jpg", 0, gps=KILCROHANE)
    entries, warnings = gp.load_sidecar(
        _sidecar(tmp_path / "s.json", _pin(*BANTRY, file="IMG_0.jpg"))
    )
    records, _ = gp.resolve([shot], entries, originals=gp.read_originals(tmp_path))
    assert warnings == [] and shot.gps_source == gp.EXIF
    assert shot.gps == pytest.approx(KILCROHANE, abs=1e-3)
    assert "EXIF GPS wins" in records["IMG_0.jpg"]["note"]


def test_a_zeroed_exif_fix_is_missing_and_the_sidecar_pin_fills_it(tmp_path):
    shot = _photo(tmp_path, "IMG_0.jpg", 0, gps=(0.0, 0.0))
    assert shot.gps is None, "(0, 0) is a stripped fix, never a place"
    entries, _ = gp.load_sidecar(_sidecar(tmp_path / "s.json", _pin(*BANTRY, file="IMG_0.jpg")))
    records, _ = gp.resolve([shot], entries)
    assert shot.gps == BANTRY and shot.gps_source == gp.PIN
    assert records["IMG_0.jpg"]["read_at"] == "2025-09-20T21:00:00+01:00"


def test_a_sidecar_entry_matches_by_sha256_and_a_wrong_sha_is_not_used(tmp_path):
    a = _photo(tmp_path, "IMG_0.jpg", 0)
    b = _photo(tmp_path, "IMG_10.jpg", 10)
    sha_a = gp.sha256_file(a.path)
    entries, _ = gp.load_sidecar(
        _sidecar(
            tmp_path / "s.json",
            _pin(*BANTRY, sha256=sha_a),  # no file name: found by its bytes
            _pin(*KILCROHANE, file="IMG_10.jpg", sha256="0" * 64),  # another file's sha
        )
    )
    _records, warnings = gp.resolve([a, b], entries)
    assert a.gps == BANTRY and a.sha256 == sha_a
    assert b.gps is None and b.gps_source == gp.NONE
    assert any("IMG_10.jpg carries another file's sha256" in w for w in warnings)


def test_sidecar_entries_with_zero_or_bad_fields_are_left_out(tmp_path):
    entries, warnings = gp.load_sidecar(
        _sidecar(
            tmp_path / "s.json",
            _pin(0.0, 0.0, file="a.jpg"),
            _pin(*BANTRY, file="b.jpg", source="guess"),
            _pin(*BANTRY, file="c.jpg", read_at="2025-09-20T21:00:00"),
            _pin(*BANTRY, file="d.jpg"),
        )
    )
    assert [e["file"] for e in entries] == ["d.jpg"]
    assert len(warnings) == 3 and "zeroed" in warnings[0]
    with pytest.raises(ValueError, match="not a gms.gps_sidecar/v1"):
        gp.load_sidecar(_bad(tmp_path))


def _bad(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"photos": []}))
    return path


def test_a_fix_outside_the_days_route_is_not_used(tmp_path):
    shot = _photo(tmp_path, "IMG_0.jpg", 0, gps=(53.27, -9.05))
    bounds = gp.parse_bounds("51.4,-10.0,51.8,-9.3")
    _records, warnings = gp.resolve([shot], [], bounds, gp.read_originals(tmp_path))
    assert shot.gps is None and shot.gps_source == gp.NONE
    assert any("outside the day's route" in w for w in warnings)
    with pytest.raises(ValueError):
        gp.parse_bounds("51.8,-9.3,51.4,-10.0")


def test_a_copy_with_no_gps_and_no_camera_is_not_the_original(tmp_path):
    stripped = _photo(tmp_path, "IMG_0.jpg", 0, camera=False)
    pinned_original = _photo(tmp_path, "IMG_10.jpg", 10)  # camera named, GPS from a pin
    exif_only = _photo(tmp_path, "IMG_20.jpg", 20, gps=KILCROHANE, camera=False)
    assert ph.not_original(stripped)
    assert not ph.not_original(pinned_original) and pinned_original.camera == "Google Pixel 8"
    assert not ph.not_original(exif_only)


# --- the build: artifacts and the preview message -------------------------------


def _day(tmp_path):
    folder = tmp_path / "photos"
    folder.mkdir()
    _save(folder / "IMG_0.jpg", 0, T0, KILCROHANE)
    _save(folder / "IMG_1.jpg", 1, T0 + timedelta(minutes=10))
    _save(folder / "IMG_2.jpg", 2, T0 + timedelta(minutes=20), camera=False)
    _save(folder / "IMG_3.jpg", 3, T0 + timedelta(minutes=30))
    return folder


def _run(tmp_path, gaz, folder, **kw):
    out = tmp_path / "out"
    hints = {"country": "Ireland", "county": "Cork", "place": "Kilcrohane"}
    result = build.run(folder, NOTES, 12, out, "ireland-2026-11", gazetteer=gaz, hints=hints, **kw)
    return result, out


def test_the_build_records_each_photos_gps_source_and_says_what_has_none(tmp_path, gaz):
    folder = _day(tmp_path)
    sha1 = gp.sha256_file(folder / "IMG_1.jpg")
    _sidecar(folder / gp.SIDECAR_NAME, _pin(*BANTRY, sha256=sha1))
    result, out = _run(tmp_path, gaz, folder, gps_originals=folder)
    assert result.errors == [], result.errors

    doc = json.loads((out / gp.RECORD_NAME).read_text())
    sources = {r["file"]: r["source"] for r in doc["photos"]}
    assert sources == {
        "IMG_0.jpg": "exif",
        "IMG_1.jpg": "google-photos-pin",
        "IMG_2.jpg": "none",
        "IMG_3.jpg": "none",
    }
    assert next(r for r in doc["photos"] if r["file"] == "IMG_2.jpg")["original"] is False
    run = {p["id"]: p for p in json.loads((out / "run.json").read_text())["photos"]}
    assert run["IMG_1.jpg"]["place"] == "Bantry" and run["IMG_1.jpg"]["place_source"] == "gps"
    assert run["IMG_3.jpg"]["place"] == "Bantry"
    assert run["IMG_3.jpg"]["place_source"] == places.BY_NOTES

    # The preview (review.json, which the phone shows before the Approve) says it plainly.
    review = json.loads((out / "Day 12 post picks" / build.REVIEW_FILE).read_text())
    assert any(
        w.startswith("no GPS for 2 photo(s): time order and county used")
        for w in review["warnings"]
    )
    assert any(w.startswith("not the original: IMG_2.jpg") for w in review["warnings"])
    assert any(
        "Google Photos map pins" in n
        for n in json.loads((out / "run.json").read_text())["place_notes"]
    )


def test_the_picks_are_recorded_by_sha256_with_the_rule_for_each(tmp_path, gaz):
    folder = _day(tmp_path)
    # A softer near-copy of IMG_1 shot 20 s later: a look-alike that must lose.
    import cv2

    Image.fromarray(cv2.GaussianBlur(_scene(1), (9, 9), 0)).save(folder / "IMG_1b.jpg", "JPEG")
    result, out = _run(tmp_path, gaz, folder)
    assert result.errors == [], result.errors
    doc = json.loads((out / build.PICKS_NAME).read_text())
    assert doc["schema"] == build.PICKS_SCHEMA
    rows = {r["file"]: r for r in doc["photos"]}
    for name, row in rows.items():
        assert row["sha256"] == gp.sha256_file(folder / name)
    assert rows["IMG_1b.jpg"]["rule"] == "look-alike" and not rows["IMG_1b.jpg"]["picked"]
    picked = [r for r in doc["photos"] if r["picked"]]
    assert picked and all(r["rule"] == "placed" and r["number"] for r in picked)
    assert all("candidate:" in r["reason"] and "paragraph" in r["reason"] for r in picked)


def test_a_no_gps_photo_may_name_only_its_notes_place_in_its_description(tmp_path, gaz):
    shot = _photo(tmp_path, "IMG_0.jpg", 0)
    shot.place = "Kilcrohane"
    assert places.named_places("Sea at Kilcrohane", gaz, ["Ireland", shot.place], True) == []
    assert places.named_places("Boats at Bantry pier", gaz, ["Ireland", shot.place], True) == [
        "Bantry"
    ]
