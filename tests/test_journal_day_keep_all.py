"""``journal-day --keep-all-photos``: the website day keeps every edited photo of the
day (at most 10, in capture order), not only the photos the model placed.

The svc-media-bridge worker passes it when it builds a day from the trip's Drive
photos folder (JP 2026-12-14, decision 1: the website keeps every edited photo of
the day; Facebook and Instagram take the first 5). No look-alike drop and no
"candidate-not-placed" drop; a photo no paragraph takes goes after the last
paragraph with no ``[photo N]`` line (the site shows unmarked photos at the end).
The face and at-most-10 checks still run."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from PIL import Image

from gomoveshift.journal_day import build

T0 = datetime(2025, 9, 20, 10, 0)
NOTES = """# Day 12: Kilcrohane

We walked 2 km from Kilcrohane along the shore. The water was calm.

Later the wind came up and we went back for tea."""
HINTS = {
    "place": "Kilcrohane, Sheep's Head",
    "country": "Ireland",
    "county": "Cork",
    "area": "Sheep's Head",
}


def _scene(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((480, 640, 3), 120, np.uint8)
    for _ in range(40):
        colour = tuple(int(c) for c in rng.integers(30, 230, 3))
        x, y = int(rng.integers(0, 640)), int(rng.integers(0, 480))
        cv2.rectangle(
            img, (x, y), (x + int(rng.integers(20, 160)), y + int(rng.integers(20, 160))),
            colour, -1,
        )  # fmt: skip
    return img


def _save(path: Path, rgb: np.ndarray, taken: datetime) -> None:
    exif = Image.Exif()
    exif[306] = taken.strftime("%Y:%m:%d %H:%M:%S")
    Image.fromarray(rgb).save(path, "JPEG", quality=95, exif=exif)


def _day(tmp_path, count=5, soft=()):
    """``count`` distinct scenes 10 minutes apart, plus IMG_1b: a softer copy of
    IMG_1 shot 20 s later (a look-alike a normal run drops). ``soft``: the indexes
    blurred hard, so they score lowest."""
    folder = tmp_path / "photos"
    folder.mkdir()
    for i in range(count):
        rgb = _scene(i)
        if i in soft:
            rgb = cv2.GaussianBlur(rgb, (31, 31), 0)
        _save(folder / f"IMG_{i:02d}.jpg", rgb, T0 + timedelta(minutes=10 * i))
    _save(
        folder / "IMG_01b.jpg",
        cv2.GaussianBlur(_scene(1), (9, 9), 0),
        T0 + timedelta(minutes=10, seconds=20),
    )
    gaz = tmp_path / "IE.txt"
    gaz.write_text("1\tKilcrohane\tKilcrohane\t\t51.5786\t-9.7044\n", encoding="utf-8")
    return folder, gaz


def _model(placed, faces=()):
    """A claude-cli runner whose reply places ``placed`` (two lists of labels, one
    per paragraph) and reports ``faces``."""
    data = {
        "heading": "Day 12: Kilcrohane",
        "paragraphs": [
            {
                "text": "We walked 2 km (about 1.2 miles) from Kilcrohane along the shore.",
                "photos": list(placed[0]),
            },
            {
                "text": "When the wind rose later on, we headed back for tea.",
                "photos": list(placed[1]),
            },
        ],
        "place_line": "Kilcrohane, Sheep's Head",
        "social_text": "We walked from Kilcrohane along the shore.",
        "country": "Ireland",
        "region": "Cork",
        "area": "Sheep's Head",
        "faces": list(faces),
        "photo_alts": [],
        "suggested_facts": [],
    }
    seen = {}

    def runner(cmd, **kw):
        seen["prompt"] = cmd[2]
        return SimpleNamespace(
            returncode=0, stdout=json.dumps({"result": json.dumps(data)}), stderr=""
        )

    return runner, seen


def _run(tmp_path, runner, folder, gaz, **kw):
    out = tmp_path / "out"
    result = build.run(
        folder, NOTES, 12, out, "ireland-2026-11", backend="claude-cli", runner=runner,
        gazetteer=gaz, hints=dict(HINTS), **kw,
    )  # fmt: skip
    return result, out


def _picks(out):
    return {p["file"]: p for p in json.loads((out / build.PICKS_NAME).read_text())["photos"]}


def _post(out):
    (folder,) = out.glob("* post picks")
    return folder, (folder / "post.txt").read_text()


def test_every_edited_photo_goes_on_the_website_look_alikes_and_unplaced_included(tmp_path):
    folder, gaz = _day(tmp_path)
    # Capture order: IMG_00, IMG_01, IMG_01b, IMG_02, IMG_03, IMG_04 (P1..P6).
    runner, seen = _model([["P1"], ["P4"]])
    result, out = _run(tmp_path, runner, folder, gaz, keep_all_photos=True)
    assert result.errors == [], result.errors
    order = ["IMG_00.jpg", "IMG_01.jpg", "IMG_01b.jpg", "IMG_02.jpg", "IMG_03.jpg", "IMG_04.jpg"]
    # The two placed photos keep their places and numbers; every other photo follows,
    # in capture order, the look-alike IMG_01b included.
    assert [p.id for p in result.picked] == [
        "IMG_00.jpg", "IMG_02.jpg", "IMG_01.jpg", "IMG_01b.jpg", "IMG_03.jpg", "IMG_04.jpg",
    ]  # fmt: skip
    picks_folder, post = _post(out)
    assert sorted(p.name for p in picks_folder.glob("*.jpg")) == [
        f"{n:02d}.jpg" for n in range(1, 7)
    ]
    # Only the placed photos have a [photo N] line; the rest sit after the text.
    assert [x for x in post.splitlines() if x.startswith("[photo")] == ["[photo 1]", "[photo 2]"]
    rows = _picks(out)
    assert sorted(rows) == sorted(order)
    assert all(r["picked"] for r in rows.values())
    rules = {f: r["rule"] for f, r in rows.items()}
    assert rules["IMG_00.jpg"] == rules["IMG_02.jpg"] == "placed"
    assert {rules[f] for f in ("IMG_01.jpg", "IMG_01b.jpg", "IMG_03.jpg", "IMG_04.jpg")} == {
        "kept-after-text"
    }
    assert "look-alike" not in rules.values() and "candidate-not-placed" not in rules.values()
    run = {p["id"]: p for p in json.loads((out / "run.json").read_text())["photos"]}
    assert run["IMG_01b.jpg"]["duplicate_of"] is None
    assert "keep-all-photos" in run["IMG_01b.jpg"]["pick_rule"]
    assert "every photo goes on the website" in seen["prompt"]


def test_without_the_flag_the_day_is_picked_as_before(tmp_path):
    folder, gaz = _day(tmp_path)
    runner, _ = _model([["P1"], ["P3"]])
    result, out = _run(tmp_path, runner, folder, gaz)
    rules = {f: r["rule"] for f, r in _picks(out).items()}
    assert rules["IMG_01b.jpg"] == "look-alike"
    assert "candidate-not-placed" in rules.values()
    assert len(result.picked) == 2


def test_more_than_ten_keeps_the_ten_best_in_capture_order_and_records_the_rest(tmp_path):
    folder, gaz = _day(tmp_path, count=11, soft=(3, 7))  # 12 photos with IMG_01b.
    runner, _ = _model([["P1"], ["P2"]])
    result, out = _run(tmp_path, runner, folder, gaz, keep_all_photos=True)
    assert result.errors == [], result.errors
    rows = _picks(out)
    over = sorted(f for f, r in rows.items() if r["rule"] == "over-the-limit")
    assert over == ["IMG_03.jpg", "IMG_07.jpg"]  # The two lowest-scoring.
    assert all(not rows[f]["picked"] and "at most 10" in rows[f]["reason"] for f in over)
    kept = [p.id for p in result.picked]
    assert len(kept) == 10 and not set(over) & set(kept)
    # After the two placed photos, the rest in capture order (the names sort so).
    assert kept[:2] == ["IMG_00.jpg", "IMG_01.jpg"]
    assert kept[2:] == sorted(set(kept) - {"IMG_00.jpg", "IMG_01.jpg"})
    picks_folder, _ = _post(out)
    assert len(list(picks_folder.glob("*.jpg"))) == 10


def test_a_photo_the_model_saw_a_face_in_is_left_out_not_appended(tmp_path):
    folder, gaz = _day(tmp_path)
    runner, _ = _model([["P1"], ["P4"]], faces=["P5"])  # P5 = IMG_03
    result, out = _run(tmp_path, runner, folder, gaz, keep_all_photos=True)
    assert result.errors == [], result.errors
    assert "IMG_03.jpg" not in [p.id for p in result.picked]
    row = _picks(out)["IMG_03.jpg"]
    assert (row["picked"], row["rule"]) == (False, "face")
    assert any("IMG_03.jpg" in w and "face" in w for w in result.warnings)


def test_a_placed_face_still_blocks_the_day(tmp_path):
    folder, gaz = _day(tmp_path)
    runner, _ = _model([["P1"], ["P4"]], faces=["P1"])
    result, _ = _run(tmp_path, runner, folder, gaz, keep_all_photos=True)
    assert any("photos with a face placed" in e for e in result.errors)


def test_keep_all_and_keep_photos_are_one_or_the_other(tmp_path):
    folder, gaz = _day(tmp_path)
    runner, _ = _model([["P1"], ["P4"]])
    with pytest.raises(ValueError, match="--keep-photos or --keep-all-photos"):
        _run(tmp_path, runner, folder, gaz, keep_all_photos=True, keep_photos=True)


def test_parser_takes_keep_all_photos():
    from gomoveshift.cli.handlers.journal_day import _build_options
    from gomoveshift.cli.parser import _build_parser

    parse = _build_parser().parse_args
    assert parse(["journal-day", "p", "--notes", "n"]).keep_all_photos is False
    args = parse(["journal-day", "p", "--notes", "n", "--keep-all-photos"])
    assert args.keep_all_photos is True
    assert _build_options(args)["keep_all_photos"] is True
    both = parse(["journal-day", "p", "--notes", "n", "--keep-all-photos", "--keep-photos"])
    with pytest.raises(ValueError, match="--keep-photos or --keep-all-photos"):
        _build_options(both)
