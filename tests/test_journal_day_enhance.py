"""A journal day's photos are enhanced before any is scored or picked, and that one
enhanced file is what is measured, published and put in the photo reel."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from gomoveshift.journal_day import build
from gomoveshift.journal_day import enhance as en
from gomoveshift.journal_day import photos as ph
from gomoveshift.journal_day import used_media as um
from gomoveshift.pipeline.photos import reel_plan as rp
from tests.test_journal_day import KILCROHANE, NOTES, _save, _scene, day  # noqa: F401
from tests.test_photo_reel import _landscape

HINTS = {"place": "Kilcrohane, Sheep's Head", "country": "Ireland", "county": "Cork"}


def _dark(seed: int) -> np.ndarray:
    """An underexposed scene: what the grade is there to fix."""
    return (_scene(seed) * 0.35).astype(np.uint8)


def _inverting(calls=None):
    """A stand-in enhancer whose effect is unmistakable: the photo inverted."""

    def enhancer(path):
        if calls is not None:
            calls.append(Path(path).name)
        rgb = np.asarray(ph.open_upright(Path(path)))
        return f"invert:{Path(path).name}", lambda: 255 - rgb

    return enhancer


# --- the enhancer and its cache ------------------------------------------------


def test_the_develop_lifts_a_dark_photo_and_scoring_sees_it(tmp_path):
    src = _save(tmp_path / "dark.jpg", _dark(3))
    enhanced = en.enhance(src, tmp_path / "cache")
    raw, seen = ph.measure(src), ph.measure(src, enhanced)
    assert seen.enhanced == enhanced and seen.path == src
    # Measured on the enhanced pixels: brighter, crisper and more colourful.
    assert seen.parts["mean"] > raw.parts["mean"] and seen.exposure > raw.exposure
    assert seen.sharpness > raw.sharpness and seen.colour > raw.colour


def test_the_enhanced_file_is_deterministic_cached_and_carries_no_exif(tmp_path):
    src = _save(tmp_path / "IMG_7.jpg", _scene(7), datetime(2025, 9, 20, 10), KILCROHANE)
    first = en.enhance(src, tmp_path / "a")
    again = en.enhance(src, tmp_path / "b")
    assert first.name == again.name and first.read_bytes() == again.read_bytes()
    assert first.name.startswith("IMG_7.") and first.suffix == ".jpg"
    exif = Image.open(first).getexif()
    assert not exif.get_ifd(0x8825) and 306 not in exif, "no GPS and no time in the file"

    stamp = first.stat().st_mtime_ns
    assert en.enhance(src, tmp_path / "a") == first and first.stat().st_mtime_ns == stamp


def test_the_cache_is_keyed_on_content_and_the_method(tmp_path):
    calls: list = []
    enhancer = _inverting(calls)
    src = _save(tmp_path / "IMG_1.jpg", _scene(1))
    one = en.enhance(src, tmp_path / "c", enhancer)
    assert en.enhance(src, tmp_path / "c", enhancer) == one
    assert calls == ["IMG_1.jpg", "IMG_1.jpg"], "identity asked each time"
    assert len(list((tmp_path / "c").iterdir())) == 1, "but rendered once"
    _save(src, _scene(2))  # same name, new pixels
    assert en.enhance(src, tmp_path / "c", enhancer) != one
    assert en.cache_name(src, "a" * 64, "m1") != en.cache_name(src, "a" * 64, "m2")


def test_a_failed_enhance_names_the_photo(tmp_path):
    src = _save(tmp_path / "IMG_9.jpg", _scene(9))

    def broken(path):
        raise RuntimeError("decoder exploded")

    with pytest.raises(en.EnhanceError, match="IMG_9.jpg.*decoder exploded"):
        en.enhance(src, tmp_path / "c", broken)
    assert not (tmp_path / "c").exists() or not any((tmp_path / "c").iterdir())


def test_a_webp_and_a_16_bit_png_are_enhanced_too(tmp_path):
    webp = tmp_path / "w.webp"
    Image.fromarray(_scene(4)).save(webp, "WEBP", quality=95)
    assert Image.open(en.enhance(webp, tmp_path / "c")).mode == "RGB"
    deep = (_scene(5)[..., 0].astype(np.uint16) * 257).astype(np.uint16)
    png = tmp_path / "d.png"
    Image.fromarray(deep).save(png)
    out = Image.open(en.enhance(png, tmp_path / "c"))
    assert out.mode == "RGB" and out.size == (640, 480)


def test_prune_keeps_only_this_runs_files(tmp_path):
    cache = tmp_path / "c"
    cache.mkdir()
    (cache / "old.x.jpg").write_bytes(b"old")
    keep = cache / "new.y.jpg"
    keep.write_bytes(b"new")
    assert en.prune(cache, [keep]) == 1
    assert [p.name for p in cache.iterdir()] == ["new.y.jpg"]
    assert en.prune(tmp_path / "absent", []) == 0


def test_a_photo_measured_raw_is_never_published():
    with pytest.raises(ValueError, match="not enhanced"):
        ph.pixels(ph.Photo(path=Path("IMG_0.jpg")))


# --- the day ------------------------------------------------------------------


def test_the_day_is_scored_and_published_from_the_enhanced_files(day, tmp_path, monkeypatch):  # noqa: F811 (the imported fixture)
    monkeypatch.setattr(en, "ENHANCER", _inverting())
    out = tmp_path / "out"
    result = build.run(
        day.folder, NOTES, 12, out, "ireland-2026-11", gazetteer=day.gaz, hints=HINTS
    )
    assert result.errors == [], result.errors
    enhanced = sorted(p.name for p in (out / en.ENHANCED_DIR).iterdir())
    assert len(enhanced) == 6 and all(n.split(".")[0].startswith("IMG_") for n in enhanced)
    for photo in result.picked:
        assert photo.enhanced.parent == out / en.ENHANCED_DIR
        assert photo.path.parent == day.folder, "EXIF, sha256 and name stay the original's"
    picks = _picks(out)
    first = result.picked[0]
    published = np.asarray(Image.open(picks / "01.jpg").convert("RGB"), np.float32)
    original = np.asarray(ph.open_upright(first.path), np.float32)
    assert np.abs(published - (255 - original)).mean() < 6, "the enhanced pixels went out"
    for jpg in [*picks.glob("*.jpg"), *(out / "instagram").glob("*.jpg")]:
        assert not Image.open(jpg).getexif().get_ifd(0x8825), f"{jpg.name} carries GPS"
    assert first.enhanced.resolve().as_uri() in (out / "review.html").read_text()


def test_a_photo_that_cannot_be_enhanced_blocks_the_day_naming_it(day, tmp_path, monkeypatch):  # noqa: F811 (the imported fixture)
    real = _inverting()

    def picky(path):
        if Path(path).name == "IMG_3.jpg":
            raise RuntimeError("grade failed")
        return real(path)

    monkeypatch.setattr(en, "ENHANCER", picky)
    out = tmp_path / "out"
    result = build.run(
        day.folder, NOTES, 12, out, "ireland-2026-11", gazetteer=day.gaz, hints=HINTS
    )
    assert len(result.errors) == 1 and "IMG_3.jpg" in result.errors[0]
    assert "grade failed" in result.errors[0]
    assert not list(out.glob("* post picks")), "nothing published, raw or not"
    assert json.loads((out / "run.json").read_text())["errors"] == result.errors
    page = (out / "review.html").read_text()
    assert "Blocked" in page and "IMG_3.jpg" in page, "the review page says why"


def test_an_unreadable_file_is_still_only_skipped(day, tmp_path):  # noqa: F811 (the imported fixture)
    (day.folder / "IMG_bad.jpg").write_bytes(b"not a photo")
    out = tmp_path / "out"
    result = build.run(
        day.folder, NOTES, 12, out, "ireland-2026-11", gazetteer=day.gaz, hints=HINTS
    )
    assert result.errors == [], result.errors
    assert any(w.startswith("skipped IMG_bad.jpg") for w in result.warnings)


def test_the_reel_stills_are_the_enhanced_files_never_graded_again(tmp_path, monkeypatch):
    from gomoveshift.pipeline.route_story import hud

    def second_grade(path, **kw):
        raise AssertionError(f"{path} graded a second time")

    monkeypatch.setattr(hud, "_load_still", second_grade)
    folder = tmp_path / "photos"
    folder.mkdir()
    t0 = datetime(2025, 9, 20, 10, 0)
    for i, x in enumerate((0.3, 0.7)):
        taken = t0 + timedelta(minutes=10 * i)
        _save(folder / f"IMG_{i}.jpg", _landscape(x, h=1560, w=2100, seed=i), taken)
    out = tmp_path / "out"
    result = build.run(
        folder, "# Day 12\n\nA calm day by the shore.", 12, out, "ireland-2026-11",
        hints={"country": "Ireland", "county": "Cork", "feature": "The shore"},
        reel_stills=["IMG_0.jpg", "IMG_1.jpg"], reel_seconds=0.4,
    )  # fmt: skip
    assert result.errors == [], result.errors
    doc = rp.load_plan(out / build.REEL_PLAN_NAME)
    assert [e["source"]["file"] for e in doc["stills"]] == ["IMG_0.jpg", "IMG_1.jpg"]
    rp.verify_stills(doc, out / build.REEL_STILLS_DIR)


def test_reel_only_measures_the_enhanced_files_too(tmp_path, monkeypatch):
    calls: list = []
    monkeypatch.setattr(en, "ENHANCER", _inverting(calls))
    folder = tmp_path / "photos"
    folder.mkdir()
    _save(folder / "IMG_0.jpg", _landscape(0.5, h=1560, w=2100), datetime(2025, 9, 20, 10))
    result = build.plan_reel_only(folder, tmp_path / "out", ["IMG_0.jpg"], seconds=0.4)
    assert result.errors == [], result.errors
    assert calls == ["IMG_0.jpg"]


def test_reel_only_stops_on_a_photo_that_cannot_be_enhanced(tmp_path, monkeypatch):
    def broken(path):
        raise RuntimeError("no")

    monkeypatch.setattr(en, "ENHANCER", broken)
    folder = tmp_path / "photos"
    folder.mkdir()
    _save(folder / "IMG_0.jpg", _scene(0), datetime(2025, 9, 20, 10))
    result = build.plan_reel_only(folder, tmp_path / "out", ["IMG_0.jpg"])
    assert result.errors and "IMG_0.jpg" in result.errors[0]
    assert not (tmp_path / "out" / build.REEL_PLAN_NAME).exists()


# --- the used-media ledger keys on the original, never the enhanced pixels ---------


def _measured(src, cache, enhancer=None):
    return ph.measure(src, en.enhance(src, cache, enhancer))


@pytest.mark.parametrize("method", ["develop", "far"])
def test_a_photo_recorded_raw_before_enhancement_is_still_used_after(tmp_path, method):
    """A ledger row written before photos were enhanced holds the original's hash.
    The same photo, enhanced, is still found as used, even when the enhance moved
    its hash past the look-alike tolerance ("far": an enhance that inverts it)."""
    src = _save(tmp_path / "IMG_4.jpg", _dark(4), datetime(2025, 9, 20, 10), KILCROHANE)
    raw = ph.measure(src)  # what every ledger row made before #843 holds
    with um.UsedMedia(tmp_path / "used.sqlite") as ledger:
        ledger.record(raw.phash, "journal:ireland-2026-11/day-3", str(src), raw.taken)
        photo = _measured(src, tmp_path / "c", None if method == "develop" else _inverting())
        if method == "far":
            enhanced_hash = ph.measure(photo.enhanced).phash
            assert ph.hamming(raw.phash, enhanced_hash) > um.MATCH_BITS, "the case is real"
        assert um.mark_used([photo], ledger, current_use="journal:ireland-2026-11/day-4") == 1
        assert photo.used_in == "journal:ireland-2026-11/day-3"


def test_a_photo_recorded_after_enhancement_is_found_too(tmp_path):
    """Rows written by an enhanced day (``record_used``) and a backfill of what was
    posted (the enhanced, EXIF-free copy) both still match the same photo later."""
    src = _save(tmp_path / "IMG_5.jpg", _scene(5), datetime(2025, 9, 20, 11), KILCROHANE)
    far = _inverting()
    photo = _measured(src, tmp_path / "c", far)
    with um.UsedMedia(tmp_path / "used.sqlite") as ledger:
        assert build.record_used(ledger, "ireland-2026-11", 5, [photo]) == 1
        (row,) = ledger.uses()
        assert row.phash == ph.measure(src).phash, "recorded under the original's hash"
        again = _measured(src, tmp_path / "c2", far)
        assert um.mark_used([again], ledger, current_use="recap:ireland-2026-11/south") == 1
    posted = tmp_path / "posted"
    posted.mkdir()
    ph.export_jpeg(photo.enhanced, posted / "01.jpg", build.PUBLISH_DIM)
    with um.UsedMedia(tmp_path / "backfill.sqlite") as ledger:
        assert ledger.record_folder(posted, "journal:ireland-2026-11/day-5")[0] == 1
        later = _measured(src, tmp_path / "c3", far)
        assert um.mark_used([later], ledger) == 1, "the posted enhanced copy is matched"


# --- licence plates -----------------------------------------------------------
# Day 21: the sheep photo showed a parked jeep's readable plate. Plates are blurred
# in the enhanced file, so every post photo, crop and reel still is made blurred.


def test_blurring_a_box_changes_it_and_nothing_else():
    rgb = np.random.default_rng(0).integers(0, 255, (120, 200, 3), dtype=np.uint8)
    out = en.blur_boxes(rgb, [(60, 40, 40, 12)]).astype(int)
    assert np.abs(out[44:50, 70:90] - rgb[44:50, 70:90].astype(int)).mean() > 20
    assert (out[100:] == rgb[100:]).all() and (out[:, :30] == rgb[:, :30]).all()


def test_a_plate_in_the_photo_is_blurred_in_the_enhanced_file(tmp_path, monkeypatch):
    src = _save(tmp_path / "IMG_9.jpg", _scene(9))
    monkeypatch.setattr(en, "plate_boxes", lambda rgb, detector: [(20, 20, 80, 24)])
    keep = lambda path: ("keep", lambda: np.asarray(ph.open_upright(Path(path))))  # noqa: E731
    enhanced = en.enhance(src, tmp_path / "cache", enhancer=keep)
    raw = np.asarray(ph.open_upright(src)).astype(int)
    got = np.asarray(Image.open(enhanced)).astype(int)
    assert (
        np.abs(got[26:40, 30:90] - raw[26:40, 30:90]).mean()
        > np.abs(got[200:, 200:] - raw[200:, 200:]).mean() + 5
    )
    assert en.plates_blurred(enhanced) == 1
    en.prune(tmp_path / "cache", [enhanced])
    assert en.plates_blurred(enhanced) == 1  # the count survives the cache prune


def test_a_blurred_plate_is_a_day_warning(day, tmp_path, monkeypatch):  # noqa: F811 (the imported fixture)
    monkeypatch.setattr(en, "plate_boxes", lambda rgb, detector: [(5, 5, 40, 12)])
    result = build.run(
        day.folder, NOTES, 12, tmp_path / "out", "ireland-2026-11", gazetteer=day.gaz,
        hints={"place": "Kilcrohane, Sheep's Head", "country": "Ireland", "county": "Cork"},
    )  # fmt: skip
    assert result.errors == [], result.errors
    assert any("licence plates blurred (1)" in w for w in result.warnings)


def test_no_plate_model_means_no_enhanced_file(tmp_path, monkeypatch):
    src = _save(tmp_path / "IMG_3.jpg", _scene(3))
    monkeypatch.setattr(en, "plate_detector", lambda: None)
    with pytest.raises(en.EnhanceError, match="IMG_3.jpg.*licence-plate model"):
        en.enhance(src, tmp_path / "cache")
    assert not list((tmp_path / "cache").glob("*.jpg"))


def _picks(out):
    """The one picks folder a build wrote (named by the day's date)."""
    (folder,) = out.glob("* post picks")
    return folder
