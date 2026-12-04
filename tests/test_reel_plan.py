"""The photo reel's saved plan (pipeline/photos/reel_plan.py): planned once before
the Approve, rendered from the plan alone after it, refused loudly when it can't be."""

from __future__ import annotations

import json
import shutil

import cv2
import numpy as np
import pytest

from gomoveshift.pipeline.photos import reel
from gomoveshift.pipeline.photos import reel_plan as rp
from tests.test_photo_reel import _landscape

FPS = 10
SECONDS = 0.6


@pytest.fixture
def stills(tmp_path):
    folder = tmp_path / "originals"
    folder.mkdir()
    paths = []
    for i, x in enumerate((0.25, 0.75, 0.5)):
        path = folder / f"PXL_{i}.png"
        cv2.imwrite(str(path), _landscape(x, h=600, w=900, seed=i)[..., ::-1])
        paths.append(path)
    return paths


def _plan(tmp_path, stills, **kw):
    kw.setdefault("seconds", SECONDS)
    kw.setdefault("fps", FPS)
    kw.setdefault("allow_low_quality", True)
    doc = rp.make_plan(stills, tmp_path / "reel-stills", **kw)
    return doc, rp.write_plan(doc, tmp_path / rp.PLAN_NAME)


def test_the_plan_round_trips_to_exactly_the_planned_shots(tmp_path, stills):
    rows = reel.plan_reel(stills, SECONDS, focus={1: (0.6, 0.55)}, allow_low_quality=True)
    doc, path = _plan(tmp_path, stills, focus={1: (0.6, 0.55)}, quote="Slow and steady.")
    loaded = rp.load_plan(path)
    assert loaded == doc
    assert rp.plan_shots_of(loaded) == [shot for _p, _a, shot in rows]
    entries = loaded["stills"]
    assert [e["order"] for e in entries] == [1, 2, 3]
    assert [e["source"]["file"] for e in entries] == ["PXL_0.png", "PXL_1.png", "PXL_2.png"]
    assert entries[1]["focus"] == {"x": 0.6, "y": 0.55, "from": "owner"}
    assert entries[0]["focus"]["from"] == "analysis"
    assert loaded["quote"] == "Slow and steady."
    # Each still's move is the planner's choice for that still (plan_shots: from its
    # content and its neighbours), saved as chosen.
    assert [e["motion"]["move"] for e in entries] == [s.move for _p, _a, s in rows]


def test_a_still_whose_sha256_changed_is_refused_naming_it(tmp_path, stills):
    _doc, path = _plan(tmp_path, stills)
    kept = tmp_path / "reel-stills" / "02.png"
    cv2.imwrite(str(kept), np.zeros((40, 60, 3), np.uint8))
    with pytest.raises(rp.ReelPlanError, match=r"still 2 02.png sha256 .* does not match"):
        rp.render_from_plan(path, tmp_path / "reel-stills", tmp_path / "out.mp4")
    assert not (tmp_path / "out.mp4").exists()


def test_a_missing_plan_or_still_is_refused_never_replanned(tmp_path, stills, monkeypatch):
    def never(*a, **kw):
        raise AssertionError("a plan render must never analyse or plan")

    monkeypatch.setattr(reel, "analyse_still", never)
    monkeypatch.setattr(reel, "plan_shots", never)
    with pytest.raises(rp.ReelPlanError, match="no reel plan"):
        rp.render_from_plan(tmp_path / rp.PLAN_NAME, tmp_path, tmp_path / "out.mp4")
    monkeypatch.undo()
    _doc, path = _plan(tmp_path, stills)
    (tmp_path / "reel-stills" / "03.png").unlink()
    with pytest.raises(rp.ReelPlanError, match="still 3 03.png is missing"):
        rp.render_from_plan(path, tmp_path / "reel-stills", tmp_path / "out.mp4")


def test_a_plan_that_breaks_its_schema_is_refused(tmp_path, stills):
    doc, path = _plan(tmp_path, stills)
    bad = json.loads(path.read_text())
    bad["stills"][0]["motion"]["move"] = "spin"
    path.write_text(json.dumps(bad))
    with pytest.raises(rp.ReelPlanError, match="motion.move must be one of"):
        rp.load_plan(path)
    bad["stills"][0]["motion"]["move"] = doc["stills"][0]["motion"]["move"]
    bad["stills"][0]["order"] = 2
    path.write_text(json.dumps(bad))
    with pytest.raises(rp.ReelPlanError, match="order must be 1"):
        rp.load_plan(path)


def test_the_render_uses_the_plans_motions_and_nothing_else(tmp_path, stills, monkeypatch):
    _doc, path = _plan(tmp_path, stills)
    edited = json.loads(path.read_text())
    # Change still 1's motion by hand: the render must move exactly as written now.
    edited["stills"][0]["motion"] = {
        "move": "push",
        "start": {"cx": 0.5, "cy": 0.5, "zoom": 1.0},
        "end": {"cx": 0.4, "cy": 0.55, "zoom": 1.1},
    }
    edited["stills"][0]["seconds"] = 0.9
    path.write_text(json.dumps(edited))
    seen = {}

    def never(*a, **kw):
        raise AssertionError("a plan render must never analyse or plan")

    def encode(paths, shots, out, fps, size, developed=False):
        seen.update(paths=list(paths), shots=list(shots), fps=fps, developed=developed)
        out.write_bytes(b"mp4")

    monkeypatch.setattr(reel, "analyse_still", never)
    monkeypatch.setattr(reel, "plan_shots", never)
    monkeypatch.setattr(reel, "_load_still", never)
    monkeypatch.setattr(reel, "_encode", encode)
    monkeypatch.setattr(rp, "_probe_frames", lambda out: reel.reel_frame_count(seen["shots"], FPS))
    rp.render_from_plan(path, tmp_path / "reel-stills", tmp_path / "out.mp4")
    assert seen["developed"] is True and seen["fps"] == FPS
    assert [p.name for p in seen["paths"]] == ["01.png", "02.png", "03.png"]
    assert seen["shots"] == rp.plan_shots_of(edited)
    assert seen["shots"][0] == reel.Shot(
        "push", reel.Window(0.5, 0.5, 1.0), reel.Window(0.4, 0.55, 1.1), 0.9
    )


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_the_plan_renders_the_reel_render_reel_makes_with_the_originals_gone(tmp_path, stills):
    """The kept developed stills are exactly the pixels each move uses, so the plan's
    render is byte-identical to a direct render, after the originals are deleted."""
    direct = reel.render_reel(
        stills, tmp_path / "direct.mp4", seconds=SECONDS, fps=FPS, allow_low_quality=True
    )
    _doc, path = _plan(tmp_path, stills)
    shutil.rmtree(stills[0].parent)  # the originals are deleted after the run
    planned = rp.render_from_plan(path, tmp_path / "reel-stills", tmp_path / "planned.mp4")
    assert planned.read_bytes() == direct.read_bytes()
