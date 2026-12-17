"""journal-day's floor: notes that name no place and photos with no GPS still give a
day that posts, in capture order, every photo under the journey's base county, with a
plain flag on the preview. GPS counts only from Google Photos full originals."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

from gomoveshift.journal_day import build, site
from gomoveshift.journal_day import gps as gp
from gomoveshift.journal_day import photos as ph
from tests.test_journal_day import _dms, _scene

KILCROHANE = (51.5786, -9.7044)
GAZ = "1\tKilcrohane\tKilcrohane\t\t51.5786\t-9.7044\n"
NO_PLACES = "# Day 12\n\nA long walk by the sea.\n\nTea after, and rain."
T0 = datetime(2025, 9, 20, 10, 0)
FLAG = "Places: county only (no GPS, no places in notes)"


def _save(path: Path, seed: int, taken=None, offset=None, gps=None) -> Path:
    exif = Image.Exif()
    exif[271], exif[272] = "Google", "Pixel 8"
    if taken:
        exif.get_ifd(0x8769)[36867] = taken.strftime("%Y:%m:%d %H:%M:%S")
        if offset:
            exif.get_ifd(0x8769)[36881] = offset
    if gps is not None:
        exif.get_ifd(0x8825).update({1: "N", 2: _dms(gps[0]), 3: "W", 4: _dms(gps[1])})
    Image.fromarray(_scene(seed)).save(path, "JPEG", quality=95, exif=exif)
    return path


@pytest.fixture
def gaz(tmp_path):
    path = tmp_path / "IE.txt"
    path.write_text(GAZ, encoding="utf-8")
    return path


def _run(tmp_path, folder, gaz, **kw):
    out = tmp_path / "out"
    hints = {"country": "Ireland", "base_region": "Cork"}
    result = build.run(
        folder, NO_PLACES, 12, out, "ireland-2026-11", gazetteer=gaz, hints=hints, **kw
    )
    assert result.errors == [], result.errors
    run = json.loads((out / "run.json").read_text())
    review = json.loads((_picks(out) / build.REVIEW_FILE).read_text())
    return result, run, review, out


def test_no_places_and_no_gps_give_capture_order_and_the_county_with_the_flag(tmp_path, gaz):
    folder = tmp_path / "photos"
    folder.mkdir()
    # File names run against capture time, so name order would be wrong.
    for name, minutes in (("A.jpg", 30), ("B.jpg", 0), ("C.jpg", 20), ("D.jpg", 10)):
        _save(folder / name, minutes, T0 + timedelta(minutes=minutes))
    result, run, review, _ = _run(tmp_path, folder, gaz)

    assert review["warnings"][0] == FLAG and run["places_flag"] == FLAG
    rows = sorted(run["photos"], key=lambda r: r["order"])
    assert [r["id"] for r in rows] == ["B.jpg", "D.jpg", "C.jpg", "A.jpg"]
    assert {r["time_source"] for r in rows} == {ph.TIME_EXIF}
    assert {r["place_label"] for r in rows} == {"County Cork"}
    assert all(r["place"] is None and r["place_source"] == "county" for r in rows)
    assert result.draft.place_line == "County Cork" and result.draft.region == "Cork"
    assert any("the journey's base county" in n for n in run["place_notes"])


def test_the_floor_ignores_a_guessed_region_and_says_so_without_a_base_county(tmp_path, gaz):
    folder = tmp_path / "photos"
    folder.mkdir()
    _save(folder / "A.jpg", 1, T0)
    out = tmp_path / "out"
    result = build.run(
        folder, NO_PLACES, 12, out, "ireland-2026-11", gazetteer=gaz,
        hints={"country": "Ireland"},
    )  # fmt: skip
    assert result.errors == [], result.errors
    flag = "Places: country only (no GPS, no places in notes, no base county for the journey)"
    assert result.warnings[0] == flag
    assert result.draft.place_line == "Ireland" and result.draft.region == ""


def test_gps_from_an_email_or_drive_copy_is_ignored(tmp_path, gaz):
    folder = tmp_path / "photos"
    folder.mkdir()
    # Coordinates in copies that are not Google Photos full originals: never used.
    _save(folder / "email.jpg", 1, T0, gps=KILCROHANE)
    _save(folder / "drive.jpg", 2, T0 + timedelta(minutes=5), gps=KILCROHANE)
    result, run, review, out = _run(tmp_path, folder, gaz)
    assert review["warnings"][0] == FLAG
    doc = json.loads((out / gp.RECORD_NAME).read_text())
    assert {r["source"] for r in doc["photos"]} == {gp.NONE}
    assert all("not a Google Photos full original" in r["ignored"] for r in doc["photos"])
    assert any(w.startswith("GPS ignored for drive.jpg, email.jpg") for w in result.warnings)
    assert {r["gps"] for r in run["photos"]} == {None}


def test_gps_counts_from_the_google_photos_original_of_the_same_photo(tmp_path):
    originals = tmp_path / "originals"
    originals.mkdir()
    _save(originals / "PXL_1.jpg", 1, T0, gps=KILCROHANE)
    _save(originals / "PXL_2.jpg", 2, T0 + timedelta(minutes=5), gps=KILCROHANE)
    copies = tmp_path / "copies"
    copies.mkdir()
    same = ph.measure(_save(copies / "PXL_1.jpg", 9, T0))  # another encode, same shot
    other_time = ph.measure(_save(copies / "PXL_2.jpg", 8, T0 + timedelta(hours=2)))
    records, warnings = gp.resolve([same, other_time], [], originals=gp.read_originals(originals))
    assert same.gps_source == gp.EXIF and same.gps == pytest.approx(KILCROHANE, abs=1e-3)
    assert records["PXL_1.jpg"]["original"] == "PXL_1.jpg"
    assert other_time.gps is None and other_time.gps_source == gp.NONE
    assert any(
        "PXL_2.jpg: the original of that name was taken at another time" in w for w in warnings
    )


def test_a_missing_capture_time_falls_back_to_file_time_then_input_order(tmp_path):
    folder = tmp_path / "photos"
    folder.mkdir()
    # 10:30 at +01:00 is 09:30 UTC: before 10:00 at +00:00, though later on the clock.
    early = _save(folder / "a_offset.jpg", 1, T0 + timedelta(minutes=30), offset="+01:00")
    late = _save(folder / "b_utc.jpg", 2, T0, offset="+00:00")
    plain = _save(folder / "c_plain.jpg", 3, T0 + timedelta(minutes=40))  # takes +00:00
    by_mtime = _save(folder / "d_mtime.jpg", 4)  # no EXIF time
    stamp = datetime(2025, 9, 20, 10, 20, tzinfo=timezone.utc).timestamp()
    os.utime(by_mtime, (stamp, stamp))
    untimed = _save(folder / "e_untimed.jpg", 5)
    os.utime(untimed, (0, 0))  # no file time either
    shots = [ph.measure(p) for p in ph.list_photos(folder)]
    notes = ph.capture_order(shots)
    by_id = {p.id: p for p in shots}
    assert by_id["a_offset.jpg"].offset == timedelta(hours=1)
    assert [p.id for p in ph.in_capture_order(shots)] == [
        "a_offset.jpg",  # 09:30 UTC
        "b_utc.jpg",  # 10:00 UTC
        "d_mtime.jpg",  # file time 10:20 UTC
        "c_plain.jpg",  # 10:40, the day's +00:00
        "e_untimed.jpg",  # no time at all: last, in input order
    ]
    sources = {p.id: p.time_source for p in shots}
    assert sources["d_mtime.jpg"] == ph.TIME_MTIME and sources["e_untimed.jpg"] == ph.TIME_INPUT
    assert any("d_mtime.jpg carry no EXIF capture time" in n for n in notes)
    assert any("e_untimed.jpg carry no capture or file time" in n for n in notes)
    assert early and late and plain


def test_the_base_county_is_set_per_journey_in_its_own_file(tmp_path):
    journeys = tmp_path / "site" / "content" / "journeys"
    journeys.mkdir(parents=True)
    (journeys / "ireland-2026-11.md").write_text(
        "---\ntrip:\n  start_date: '2026-11-01'\n  base_region: County Kerry\n---\nbody\n"
    )
    (journeys / "wales-2027-03.md").write_text("---\ntrip:\n  start_date: '2027-03-01'\n---\n")
    region, how = site.journey_base_region(tmp_path / "site", "ireland-2026-11")
    assert region == "County Kerry" and "trip.base_region" in how
    region, how = site.journey_base_region(tmp_path / "site", "wales-2027-03")
    assert region == "" and "sets no trip.base_region" in how
    assert site.journey_base_region("", "ireland-2026-11")[0] == ""
    assert site.journey_base_region(tmp_path / "site", "../etc")[0] == ""


RANGED = (
    "---\ntrip:\n  start_date: '2026-11-01'\n  base_region: County Kerry\n"
    "  base_regions:\n"
    "  - {from_day: 12, to_day: 13, region: County Cork}\n"
    "  - {from_day: 16, region: County Donegal}\n"
    "  - {from_day: 9, to_day: 2, region: Nowhere}\n"
    "---\nbody\n"
)


def _journey(tmp_path, text: str) -> Path:
    journeys = tmp_path / "site" / "content" / "journeys"
    journeys.mkdir(parents=True, exist_ok=True)
    (journeys / "ireland-2026-11.md").write_text(text)
    return tmp_path / "site"


def test_a_day_inside_a_range_takes_that_ranges_county(tmp_path):
    root = _journey(tmp_path, RANGED)
    region, how = site.journey_base_region(root, "ireland-2026-11", 13)
    assert region == "County Cork" and "trip.base_regions (Days 12-13)" in how
    region, how = site.journey_base_region(root, "ireland-2026-11", 16)
    assert region == "County Donegal" and "(Day 16)" in how


def test_a_day_in_no_range_falls_back_to_the_trip_base_region(tmp_path):
    root = _journey(tmp_path, RANGED)
    region, how = site.journey_base_region(root, "ireland-2026-11", 14)
    assert region == "County Kerry" and "trip.base_region in" in how
    assert "no trip.base_regions entry covers Day 14" in how
    assert "1 entry of trip.base_regions not well formed" in how
    assert site.journey_base_region(root, "ireland-2026-11")[0] == "County Kerry"


def test_nothing_set_for_the_day_gives_the_country_and_the_flag(tmp_path, gaz):
    root = _journey(tmp_path, "---\ntrip:\n  start_date: '2026-11-01'\n---\n")
    region, how = site.journey_base_region(root, "ireland-2026-11", 12)
    assert region == "" and "sets no trip.base_region" in how
    folder = tmp_path / "photos"
    folder.mkdir()
    _save(folder / "A.jpg", 1, T0)
    result = build.run(
        folder, NO_PLACES, 12, tmp_path / "out", "ireland-2026-11", gazetteer=gaz,
        hints={"country": "Ireland", "base_region": region},
    )  # fmt: skip
    assert result.errors == [], result.errors
    flag = "Places: country only (no GPS, no places in notes, no base county for the journey)"
    assert result.warnings[0] == flag
    assert result.draft.place_line == "Ireland" and result.draft.region == ""


def _picks(out):
    """The one picks folder a build wrote (named by the day's date)."""
    (folder,) = out.glob("* post picks")
    return folder
