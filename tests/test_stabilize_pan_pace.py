"""The stabiliser evens out an uneven pan, not only high-frequency shake.

Synthetic trajectories and frames only: no video, no ffmpeg.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import pytest

from gomoveshift.pipeline import stabilize


H, W = 72, 128


def _frames(offsets):
    """Windows cropped from one wide texture: a window that moves is a camera that moved."""
    rng = np.random.default_rng(7)
    big = rng.random((H + 20, W + 400)).astype(np.float32)
    k = np.ones(3, dtype=np.float32) / 3
    big = np.apply_along_axis(lambda r: np.convolve(r, k, "same"), 1, big)
    big = np.apply_along_axis(lambda c: np.convolve(c, k, "same"), 0, big)
    tex = 40 + 180 * big
    return [tex[10 : 10 + H, 20 + int(dx) : 20 + int(dx) + W].astype(np.uint8) for dx, _ in offsets]


def _surge_offsets():
    """A pan at 1 px/frame that speeds to 4 px/frame for 20 frames, then slows."""
    speeds = [1] * 20 + [4] * 20 + [1] * 30
    return [(int(x), 0) for x in np.concatenate([[0], np.cumsum(speeds)])]


def _constant_pan():
    return [(i * 2, 0) for i in range(71)]


def _static():
    return [(0, 0)] * 71


def test_surge_pan_has_pace_unevenness_above_the_bar():
    assert stabilize.pace_unevenness(_frames(_surge_offsets())) >= stabilize.MOTION_MIN_INPUT_PACE


def test_a_short_rush_in_a_long_steady_pan_still_counts():
    """A 20-frame rush inside a 10 s steady pan is what an operator does; averaging
    over the whole clip would water it down below the bar, so the worst stretch counts."""
    speeds = [1] * 140 + [4] * 20 + [1] * 140
    offsets = [(int(x), 0) for x in np.concatenate([[0], np.cumsum(speeds)])]
    long_clip = stabilize.pace_unevenness(_frames(offsets))
    short_clip = stabilize.pace_unevenness(_frames(_surge_offsets()))
    assert long_clip >= stabilize.MOTION_MIN_INPUT_PACE
    assert long_clip >= 0.8 * short_clip


@pytest.mark.parametrize("offsets", [_constant_pan(), _static()], ids=["constant-pan", "static"])
def test_steady_footage_has_no_pace_unevenness(offsets):
    assert stabilize.pace_unevenness(_frames(offsets)) < stabilize.MOTION_MIN_INPUT_PACE


def test_pace_needs_enough_frames():
    with pytest.raises(ValueError):
        stabilize.pace_unevenness(_frames([(0, 0)] * 3))


def _speed(path):
    return np.diff(np.asarray(path, dtype=np.float64)[:, 0])


def test_the_smoothed_path_evens_the_speed_of_a_surge():
    path = np.concatenate([[0], np.cumsum([1.0] * 40 + [4.0] * 40 + [1.0] * 40)])[:, None]
    path = np.hstack([path, np.zeros_like(path), np.zeros_like(path)])
    smooth = stabilize.smooth_camera_path(path)
    raw_swing = np.ptp(_speed(path)[20:-20])
    new_swing = np.ptp(_speed(smooth)[20:-20])
    assert new_swing < raw_swing * 0.6


def test_a_constant_pan_and_a_static_path_are_not_changed():
    pan = np.arange(120, dtype=np.float64)[:, None] * np.array([[3.0, 1.0, 0.001]])
    assert np.allclose(stabilize.smooth_camera_path(pan), pan, atol=1e-6)
    still = np.zeros((90, 3))
    assert np.allclose(stabilize.smooth_camera_path(still), still)


def _edge_free(corr, w, h):
    return stabilize.correction_is_edge_free(corr, w, h)


def test_clamp_keeps_every_correction_inside_the_zoom_margin():
    w, h = 1080, 1920
    big = np.array([[0.0, 0.0, 0.0], [400.0, -300.0, 0.0], [0.0, 0.0, 0.2], [10.0, 10.0, 0.001]])
    assert not _edge_free(big[1], w, h)
    clamped = stabilize.clamp_to_margin(big, w, h)
    assert clamped.shape == big.shape
    assert all(_edge_free(c, w, h) for c in clamped)
    assert np.allclose(clamped[0], 0)
    assert np.allclose(clamped[3], big[3]), "a correction that fits is left alone"
    # as much as fits: the clamp is not just zero
    assert abs(clamped[1][0]) > 0.02 * w * 0.5
    assert np.allclose(clamped[1][:2] / big[1][:2], clamped[1][0] / big[1][0])


def test_zoom_stays_within_the_cap():
    assert 1.0 < stabilize.CLIP_ZOOM <= stabilize.CLIP_ZOOM_MAX <= 1.08


def test_zoom_is_raised_only_when_needed_and_never_past_the_cap():
    w, h = 320, 180
    small = np.array([[2.0, 2.0, 0.0]] * 20)
    assert stabilize.zoom_for(small, w, h) == stabilize.CLIP_ZOOM
    medium = np.array([[0.0, 6.0, 0.0]] * 20)  # 6 px vertical on 180 px: needs > 4 %
    assert stabilize.CLIP_ZOOM < stabilize.zoom_for(medium, w, h) <= stabilize.CLIP_ZOOM_MAX
    huge = np.array([[0.0, 90.0, 0.0]] * 20)
    assert stabilize.zoom_for(huge, w, h) == stabilize.CLIP_ZOOM_MAX


def test_clip_corrections_never_show_an_edge(monkeypatch):
    """A surge bigger than the margin is corrected as far as it fits."""
    geometry = stabilize.ClipGeometry(160, 90, "30")
    surge = np.concatenate([[0], np.cumsum([1.0] * 30 + [40.0] * 6 + [1.0] * 30)])
    steps = np.diff(surge)
    raw = stabilize.smooth_camera_path(np.stack([surge, 0 * surge, 0 * surge], axis=1)) - np.stack(
        [surge, 0 * surge, 0 * surge], axis=1
    )
    assert any(not _edge_free(c, 160, 90) for c in raw), "premise: unclamped, an edge shows"
    clamped = stabilize.clamp_to_margin(raw, geometry.width, geometry.height)
    assert all(_edge_free(c, 160, 90) for c in clamped)
    assert len(steps) + 1 == len(clamped)


# --- gate ---------------------------------------------------------------------


def test_uneven_pace_alone_now_triggers_the_work():
    gate = stabilize.gate_on_motion(0.165, 0.15, 0.0, input_pace=1.2, output_pace=0.3)
    assert gate.passed, gate.reason
    assert gate.trigger == "pace"
    assert (gate.input_pace, gate.output_pace) == (1.2, 0.3)


def test_jitter_alone_still_triggers_the_work():
    gate = stabilize.gate_on_motion(4.0, 0.5, 0.0, input_pace=0.0, output_pace=0.0)
    assert gate.passed and gate.trigger == "jitter"


def test_both_measures_can_trigger():
    gate = stabilize.gate_on_motion(4.0, 0.5, 0.0, input_pace=1.2, output_pace=0.3)
    assert gate.passed and gate.trigger == "jitter+pace"


def test_a_steady_clip_is_nothing_to_stabilise():
    gate = stabilize.gate_on_motion(0.1, 0.1, 0.0, input_pace=0.02, output_pace=0.02)
    assert not gate.passed and gate.trigger == ""
    assert "nothing to stabilise" in gate.reason


def test_pace_not_improved_is_rejected_and_named():
    gate = stabilize.gate_on_motion(0.1, 0.1, 0.0, input_pace=1.2, output_pace=1.1)
    assert not gate.passed and gate.trigger == "pace"
    assert "pace" in gate.reason and "nothing to stabilise" not in gate.reason


def test_borders_still_reject_a_pace_fix():
    gate = stabilize.gate_on_motion(0.1, 0.1, 0.5, input_pace=1.2, output_pace=0.2)
    assert not gate.passed and "border" in gate.reason


def _judge(inp, out):
    def reader(path, **kw):
        return inp if str(path) == "in" else out

    return stabilize.judge_stabilisation("in", "out", read_frames=reader)


def test_judge_keeps_a_surge_pan_made_even():
    even = [(int(round(x)), 0) for x in np.linspace(0, _surge_offsets()[-1][0], 71)]
    gate = _judge(_frames(_surge_offsets()), _frames(even))
    assert gate.trigger in ("pace", "jitter+pace")
    assert gate.output_pace < gate.input_pace * stabilize.MOTION_MAX_RESIDUAL_RATIO
    assert gate.passed, gate.reason


def test_judge_leaves_a_constant_pan_and_a_static_clip_alone():
    for offsets in (_constant_pan(), _static()):
        gate = _judge(_frames(offsets), _frames(offsets))
        assert not gate.passed and "nothing to stabilise" in gate.reason


# --- record -------------------------------------------------------------------


def test_the_record_carries_pace_measures_and_the_trigger(tmp_path, monkeypatch):
    src = tmp_path / "pan.mp4"
    src.write_bytes(b"x")
    monkeypatch.setattr(
        stabilize, "probe_clip_geometry", lambda *a, **k: stabilize.ClipGeometry(160, 90, "30")
    )
    monkeypatch.setattr(stabilize, "clip_corrections", lambda *a, **k: np.zeros((3, 3)))
    monkeypatch.setattr(stabilize, "probe_stream_spec", lambda *a, **k: None)
    monkeypatch.setattr(
        stabilize, "_warp_encode", lambda s, out, *a, **k: Path(out).write_bytes(b"y")
    )
    gate = stabilize.gate_on_motion(0.165, 0.15, 0.0, input_pace=1.2, output_pace=0.3)
    out, record = stabilize.stabilise_clip(src, tmp_path / "w", judge=lambda *a, **k: gate)
    assert out != src
    assert record["input_pace"] == 1.2 and record["output_pace"] == 0.3
    assert record["trigger"] == "pace"
    assert "pace" in record["reason"]
    assert record["applied"] is True


def test_a_rejected_record_names_what_triggered(tmp_path, monkeypatch):
    src = tmp_path / "pan.mp4"
    src.write_bytes(b"x")
    monkeypatch.setattr(
        stabilize, "probe_clip_geometry", lambda *a, **k: stabilize.ClipGeometry(160, 90, "30")
    )
    monkeypatch.setattr(stabilize, "clip_corrections", lambda *a, **k: np.zeros((3, 3)))
    monkeypatch.setattr(stabilize, "probe_stream_spec", lambda *a, **k: None)
    monkeypatch.setattr(
        stabilize, "_warp_encode", lambda s, out, *a, **k: Path(out).write_bytes(b"y")
    )
    gate = stabilize.gate_on_motion(0.1, 0.1, 0.0, input_pace=1.2, output_pace=1.1)
    out, record = stabilize.stabilise_clip(src, tmp_path / "w", judge=lambda *a, **k: gate)
    assert out == src and record["applied"] is False
    assert record["trigger"] == "pace" and "pace" in record["reason"]
