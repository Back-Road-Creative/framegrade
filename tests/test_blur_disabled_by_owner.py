"""Blur is off on every publish, queue and photo path (owner decision, 2026-12-05).

The owner turned privacy blur off for every video and photo: long forms, reels,
route stories, wherever they are made. The blur masked grass, cattle, sheep and
part of a cottage and never a person. These tests pin that nothing on the
publish, queue, photo and route-story side runs the blur or mask step, and that
no gate holds a delivery for a missing or unverified blur attestation. The video
render side is pinned in ``test_blur_disabled_video.py``. Any other hold is
untouched and tested elsewhere.
"""

import ast
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import gomoveshift
from gomoveshift.publishing import dispatch as dsp

PACKAGE = Path(gomoveshift.__file__).parent

#: The publish, queue, photo and route-story side of the package.
SCOPE = (
    "publishing",
    "cli/handlers/photos.py",
    "pipeline/photos",
    "pipeline/route_story/privacy.py",
)

#: The calls that detect, mask or blur media. None may be called from SCOPE.
BLUR_STEP_CALLS = {
    "blur_faces_for_publish",
    "apply_blur",
    "detect_and_track",
    "materialize_mask_video",
    "_build_day_blur_mask",
    "_build_blur_filter_complex",
    "render_mask_frame",
}


def _scoped_files():
    for entry in SCOPE:
        path = PACKAGE / entry
        yield from [path] if path.is_file() else sorted(path.rglob("*.py"))


def _called_names(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                yield node.lineno, func.id
            elif isinstance(func, ast.Attribute):
                yield node.lineno, func.attr


def test_no_publish_or_photo_module_calls_the_blur_or_mask_step():
    offenders = []
    for path in _scoped_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for lineno, name in _called_names(tree):
            if name in BLUR_STEP_CALLS:
                offenders.append(f"{path.relative_to(PACKAGE)}:{lineno} calls {name}")
    assert offenders == [], "blur disabled by owner 2026-12-05:\n" + "\n".join(offenders)


def test_no_publish_or_photo_module_imports_the_blur_step_from_redactcam():
    offenders = []
    for path in _scoped_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("redactcam")
            ):
                for alias in node.names:
                    if alias.name in BLUR_STEP_CALLS:
                        offenders.append(
                            f"{path.relative_to(PACKAGE)}:{node.lineno} imports {alias.name}"
                        )
    assert offenders == [], "\n".join(offenders)


def test_photo_attestation_reports_blur_disabled_without_loading_models(monkeypatch):
    from gomoveshift.pipeline.photos import face_filter

    def boom(*_a, **_k):
        raise AssertionError("no detector may be resolved with blur off")

    monkeypatch.setattr(face_filter, "_drive", boom, raising=False)
    classes = face_filter.attestable_privacy_classes()
    assert set(classes) == set(dsp.PRIVACY_REQUIRED_CLASSES)
    for entry in classes.values():
        assert entry["state"] == dsp.PRIVACY_INCONCLUSIVE
        assert "blur disabled by owner 2026-12-05" in entry["reason"]


def test_a_photo_is_never_withheld_for_a_privacy_region(tmp_path):
    import cv2
    import numpy as np

    from gomoveshift.pipeline.photos import face_filter

    path = tmp_path / "a.jpg"
    cv2.imwrite(str(path), np.zeros((8, 8, 3), np.uint8))

    assert not hasattr(face_filter, "_detect_regions")
    assert face_filter.should_withhold_photo(str(path)) is False
    assert not hasattr(face_filter, "blur_faces_for_publish")


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required")
def test_private_video_render_returns_its_input_frames(tmp_path, monkeypatch):
    import redactcam

    from gomoveshift.pipeline.photos import night_private_video as npv

    for name in ("apply_blur", "detect_and_track", "materialize_mask_video"):
        monkeypatch.setattr(
            redactcam,
            name,
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("blur ran")),
            raising=False,
        )
    source = tmp_path / "in.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=160x120:rate=10:duration=1",
            "-pix_fmt",
            "yuv420p",
            "-y",
            str(source),
        ],
        check=True,
    )
    output = tmp_path / "out.mp4"
    evidence = npv._render_private_video(source, output, tmp_path / "mask.mkv")
    assert isinstance(evidence, dict)

    def frames(path):
        done = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path), "-f", "framemd5", "-"],
            check=True,
            capture_output=True,
            text=True,
        )
        return [
            line.split(",")[-1].strip()
            for line in done.stdout.splitlines()
            if not line.startswith("#")
        ]

    assert frames(output) == frames(source)


class TestPublishGate:
    def test_no_attestation_is_not_a_hold(self):
        assert dsp.privacy_hold_reason(None) is None
        assert dsp.privacy_hold_reason({}) is None

    def test_all_inconclusive_is_not_a_hold(self):
        doc = {
            "classes": {
                n: {"state": "inconclusive", "reason": "x"} for n in dsp.PRIVACY_REQUIRED_CLASSES
            }
        }
        assert dsp.privacy_hold_reason(doc) is None

    def test_a_failed_class_is_not_a_hold(self):
        doc = {"classes": {n: {"state": "failed"} for n in dsp.PRIVACY_REQUIRED_CLASSES}}
        assert dsp.privacy_hold_reason(doc) is None

    def test_queue_time_ignores_an_unverified_attestation(self, tmp_path):
        from gomoveshift.publishing import queue_time

        (tmp_path / "plan.json").write_text("{}")
        doc = {"classes": {n: {"state": "inconclusive"} for n in dsp.PRIVACY_REQUIRED_CLASSES}}
        (tmp_path / "day_2026-12-05_privacy_attestation.json").write_text(json.dumps(doc))
        assert queue_time._privacy_problem([{"sidecar_path": str(tmp_path / "plan.json")}]) is None
        assert queue_time._privacy_problem([]) is None


def test_a_day_with_no_blur_sidecar_is_not_held_by_the_mask_gate(tmp_path):
    from gomoveshift.publishing import mask_frame_gate

    day = tmp_path / "st" / "day_2026-12-05"
    day.mkdir(parents=True)
    (day / "day_2026-12-05_raw.mp4").write_bytes(b"")  # a render artefact, but no blur sidecar
    assert mask_frame_gate.mask_frame_refusal(tmp_path / "st", drive="kerry", record=False) is None
