"""Scoring helpers of ``tools/bench_enhance.py`` (pure numpy / OpenCV; no torch, no pyiqa)."""

import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import bench_enhance as b  # noqa: E402


def test_trajectory_residual_is_zero_for_a_constant_velocity_pan():
    traj = np.stack([np.arange(60) * 3.0, np.arange(60) * -1.5], axis=1)
    assert b.trajectory_residual(traj, 15) == pytest.approx(0.0, abs=1e-9)


def test_trajectory_residual_measures_alternating_jitter():
    jitter = np.where(np.arange(200) % 2 == 0, 2.0, -2.0)
    traj = np.stack([jitter, np.zeros(200)], axis=1)
    # a 15-tap mean of a +-2 square wave sits at -+2/15 (8 of one sign, 7 of the other),
    # opposite the sample, so the residual is 2 * 16/15 (edges add a little)
    assert b.trajectory_residual(traj, 15) == pytest.approx(2.0 * 16 / 15, rel=0.01)


def test_make_shake_path_is_deterministic_and_scaled():
    a = b.make_shake_path(180, 7, pan_px=500, shake_px=6, rot_deg=0.35)
    c = b.make_shake_path(180, 7, pan_px=500, shake_px=6, rot_deg=0.35)
    assert np.array_equal(a["x"], c["x"]) and np.array_equal(a["angle"], c["angle"])
    jitter = a["x"] - a["x_smooth"]
    assert jitter.std() == pytest.approx(6.0, rel=1e-6)
    assert a["x_smooth"][0] == pytest.approx(0.0) and a["x_smooth"][-1] == pytest.approx(500.0)
    assert b.make_shake_path(180, 8, pan_px=500, shake_px=6, rot_deg=0.35)["x"][5] != a["x"][5]


def _rot(deg):
    a = np.radians(deg)
    return np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]])


def test_output_camera_path_identity_warp_keeps_the_input_path():
    path = b.make_shake_path(60, 3, pan_px=200, shake_px=5, rot_deg=0.4)
    eye = [np.array([[1.0, 0, 0], [0, 1.0, 0]])] * 60
    pos, roll = b.output_camera_path(path["x"], path["y"], path["angle"], eye, (640, 360))
    assert np.allclose(pos[:, 0], path["x"]) and np.allclose(pos[:, 1], path["y"])
    assert np.allclose(roll, path["angle"])


def test_output_camera_path_of_a_perfect_stabiliser_is_the_smooth_path():
    """Warps that turn every shaky input frame into the shake-free view give the smooth path."""
    path = b.make_shake_path(90, 5, pan_px=300, shake_px=6, rot_deg=0.35)
    c = np.array([640.0, 360.0])
    warps = []
    for k in range(90):
        r_inv = _rot(-path["angle"][k])
        s_minus_t = np.array(
            [path["x_smooth"][k] - path["x"][k], path["y_smooth"][k] - path["y"][k]]
        )
        t = c - r_inv @ c + r_inv @ s_minus_t
        warps.append(np.hstack([r_inv, t[:, None]]))
    pos, roll = b.output_camera_path(path["x"], path["y"], path["angle"], warps, c)
    assert np.allclose(pos[:, 0], path["x_smooth"]) and np.allclose(pos[:, 1], path["y_smooth"])
    assert np.allclose(roll, 0.0, atol=1e-9)
    smooth = np.stack([path["x_smooth"], path["y_smooth"]], axis=1)
    assert b.trajectory_residual(pos, 15) == pytest.approx(b.trajectory_residual(smooth, 15))
    shaky = np.stack([path["x"], path["y"]], axis=1)
    assert b.trajectory_residual(shaky, 15) > 3.0


def test_pick_set_change_reports_overlap_and_moves():
    ch = b.pick_set_change(["a", "b", "c", "d"], ["b", "c", "d", "e"])
    assert ch == {"overlap": 3, "jaccard": 0.6, "added": ["e"], "removed": ["a"]}
    assert b.pick_set_change([], [])["jaccard"] == 1.0


def test_best_by_respects_direction_and_skips_missing():
    rows = {
        "raw": {"niqe": 4.0, "musiq": 60.0},
        "x": {"niqe": 3.5},
        "y": {"musiq": 61.0, "niqe": None},
    }
    assert b.best_by(rows, "niqe", lower_better=True) == "x"
    assert b.best_by(rows, "musiq", lower_better=False) == "y"
    assert b.best_by(rows, "lpips", lower_better=True) is None


def test_markdown_table_marks_missing_values_na():
    text = b.markdown_table({"raw": {"m": 1.23456}, "dev": {}}, [("m", "M")], "method")
    assert text.splitlines()[0] == "| method | M |"
    assert "| raw | 1.235 |" in text and "| dev | n/a |" in text


def test_classical_is_deterministic_and_shape_preserving():
    rng = np.random.default_rng(1)
    img = rng.integers(0, 255, (64, 96, 3), dtype=np.uint8)
    out1, out2 = b.classical(img), b.classical(img)
    assert out1.shape == img.shape and out1.dtype == np.uint8
    assert np.array_equal(out1, out2)


def test_detail_crop_box_finds_the_textured_region():
    img = np.full((300, 300, 3), 128, np.uint8)
    rng = np.random.default_rng(2)
    img[200:280, 20:100] = rng.integers(0, 255, (80, 80, 3), dtype=np.uint8)
    y, x = b.detail_crop_box(img, 80)
    assert 160 <= y <= 220 and 0 <= x <= 40
