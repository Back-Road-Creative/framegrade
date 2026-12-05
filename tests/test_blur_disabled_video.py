"""Video blur is off for every render (owner decision, 2026-12-05).

``blur_required`` is the one switch every video gate keys on (mask present, frame pairing,
cabin coverage, marker proof, the detection stage, preflight, calibration), so a config that
asks for blur still renders nothing blurred and nothing waits for a mask.
"""

from types import SimpleNamespace

import pytest

from gomoveshift.pipeline import blur_gate
from gomoveshift.pipeline.stages.blur_detection import BlurDetectionStage


@pytest.fixture(autouse=True)
def _shipped_state(monkeypatch):
    monkeypatch.setattr(blur_gate, "_BLUR_ARMED", False)


def _config(*, enabled=True, skip=False):
    return SimpleNamespace(drive=SimpleNamespace(blur_enabled=enabled, skip_blur=skip))


@pytest.mark.parametrize("enabled, skip", [(True, False), (True, True), (False, False)])
def test_video_blur_is_never_required(enabled, skip):
    assert blur_gate.blur_required(_config(enabled=enabled, skip=skip)) is False


def test_the_detection_stage_never_runs(monkeypatch):
    ctx = SimpleNamespace(config=_config(), skip_stages=set(), stages_completed=set())
    assert BlurDetectionStage().should_run(ctx) is False
    monkeypatch.setattr(blur_gate, "_BLUR_ARMED", True)  # control: the stage was runnable
    assert BlurDetectionStage().should_run(ctx) is True
