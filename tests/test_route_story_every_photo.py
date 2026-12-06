"""``--every-photo``, ``--photo-captions-json`` and ``--still-source pregraded``.

The route reel (``journal-day``) shows every placed photo of the day, each
captioned with where it was taken and drawn from its enhanced file. Nothing is
dropped to fit: the map gives way, and a plan that still does not fit is refused
before any render.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from PIL import Image

from gomoveshift.pipeline.route_story import assembly as assembly_module
from gomoveshift.pipeline.route_story import film
from gomoveshift.pipeline.route_story import hud
from gomoveshift.pipeline.route_story.assembly import MAP_SETTLE_SECONDS
from gomoveshift.pipeline.route_story.still_selection import (
    EVERY_PHOTO_MIN_MAP_SECONDS,
    every_photo_map_seconds,
)

SOCIAL = {"intro_seconds": 6.0, "recap_seconds": 4.0}


def test_sixteen_photos_fit_a_90_second_reel_and_the_map_takes_the_rest():
    # Dec 5 (Day 20): 16 photos; the old cap showed 6 of them.
    map_seconds = every_photo_map_seconds(
        length_seconds=90.0, kept_count=16, mapped_count=16, photo_seconds=2.0, **SOCIAL
    )
    total = 6.0 + 4.0 + map_seconds + 16 * 2.0 + 16 * MAP_SETTLE_SECONDS
    assert total == pytest.approx(90.0)
    assert map_seconds >= EVERY_PHOTO_MIN_MAP_SECONDS


def test_a_plan_that_cannot_hold_every_photo_is_refused_and_says_why():
    with pytest.raises(ValueError) as err:
        every_photo_map_seconds(
            length_seconds=90.0,
            kept_count=16,
            mapped_count=16,
            photo_seconds=2.0,
            extra_seconds=61.0,  # a minute-long clip plus its arrival hold
            **SOCIAL,
        )
    message = str(err.value)
    assert "every photo does not fit in 90.0s" in message and "16 photos" in message
    assert "61.0s of video" in message


def _argv(tmp_path, *extra: str) -> list[str]:
    return [
        *("--gpx", str(tmp_path / "t.gpx"), "--recorded-on", "2026-12-05"),
        *("--photos-dir", str(tmp_path), "--output", str(tmp_path / "out.mp4")),
        *("--national-raster", str(tmp_path / "n.tif"), "--national-credit", "n"),
        *("--local-raster", str(tmp_path / "l.tif"), "--local-credit", "l"),
        *("--local-bounds", "-9", "54", "-8", "55"),
        *extra,
    ]


@pytest.mark.parametrize(
    "extra",
    [("--still-source", "pregraded"), ("--pixels-dir", ".")],
)
def test_pregraded_stills_and_their_folder_go_together(tmp_path, capsys, extra):
    with pytest.raises(SystemExit):
        film.main(_argv(tmp_path, *extra))
    assert "--still-source pregraded and --pixels-dir go together" in capsys.readouterr().err


def test_captions_must_be_an_object_of_names(tmp_path, capsys):
    captions = tmp_path / "captions.json"
    captions.write_text('["Ardara"]', encoding="utf-8")
    with pytest.raises(SystemExit):
        film.main(_argv(tmp_path, "--photo-captions-json", str(captions)))
    assert "JSON object of name -> caption" in capsys.readouterr().err


def test_main_never_drops_a_still_for_the_cap_under_every_photo():
    source = Path(film.__file__).read_text(encoding="utf-8")
    assert "if not args.every_photo and len(all_kept_stills) > cap_limit:" in source
    main = next(
        n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "main"
    )
    calls = {
        n.func.id: n.lineno
        for n in ast.walk(main)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    # The caption gate and the length gate both run before any render.
    assert calls["every_photo_map_seconds"] < calls["render_route_story_film"]
    assert source.index("placed photos with no place caption") < source.index(
        "timeline = render_route_story_film("
    )


def test_pregraded_pixels_are_found_by_the_photos_name(tmp_path):
    (tmp_path / "IMG_1.jpg.jpg").write_bytes(b"x")
    assert hud.pregraded_pixels(tmp_path / "photos" / "IMG_1.jpg", tmp_path) == (
        tmp_path / "IMG_1.jpg.jpg"
    )
    with pytest.raises(ValueError, match="no graded pixels"):
        hud.pregraded_pixels(Path("IMG_2.jpg"), tmp_path)
    (tmp_path / "IMG_1.jpg.png").write_bytes(b"x")
    with pytest.raises(ValueError, match="2 graded files"):
        hud.pregraded_pixels(Path("IMG_1.jpg"), tmp_path)


def test_a_pregraded_still_reads_the_enhanced_pixels_not_the_original(tmp_path, monkeypatch):
    original = tmp_path / "photos" / "walk.jpg"
    original.parent.mkdir()
    Image.new("RGB", (40, 30), (0, 0, 0)).save(original)
    pixels = tmp_path / "pixels"
    pixels.mkdir()
    Image.new("RGB", (40, 30), (210, 40, 40)).save(pixels / "walk.jpg.jpg", quality=95)
    monkeypatch.setenv(hud.PIXELS_DIR_ENV, str(pixels))
    still = hud._load_still(original, source="pregraded")
    red, green, _ = still.convert("RGB").getpixel((still.width // 2, still.height // 2))
    assert red > 150 and green < 100
    monkeypatch.delenv(hud.PIXELS_DIR_ENV)
    with pytest.raises(ValueError, match="needs --pixels-dir"):
        hud._load_still(original, source="pregraded")


def test_a_placed_still_draws_its_place_caption(tmp_path, monkeypatch):
    drawn = []
    monkeypatch.setattr(
        assembly_module, "_load_still", lambda path, source: Image.new("RGB", (64, 36))
    )
    monkeypatch.setattr(assembly_module, "_save_frame", lambda image, frames, frame, **_: None)
    monkeypatch.setattr(
        assembly_module, "_draw_photo_label", lambda image, text: drawn.append(text)
    )

    class _Photo:
        source = tmp_path / "x.jpg"

    assembly_module._append_photo(tmp_path, 0, _Photo(), 1, 1.0, 64, 36, mapped=True)
    assert drawn == []
    assembly_module._append_photo(
        tmp_path, 0, _Photo(), 1, 1.0, 64, 36, mapped=True, caption="Near Narin, County Donegal"
    )
    assert drawn == ["Near Narin, County Donegal"]
