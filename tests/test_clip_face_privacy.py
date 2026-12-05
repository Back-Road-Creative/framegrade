"""A phone clip's privacy blur lands on people's faces and plates, never on animals or
buildings (owner, 2026-12-05: sheep faces and part of a cottage were blurred on a
standalone phone reel).

The camera barely moves on such a clip, so a face-model hit on a sheep or on a cottage
wall re-detects on every sample and passes the drive's two-detection confirmation. Every
detector here is a stub: the scene is a static clip with two sheep, a cottage window, a
person, a close-up face with no body in frame, and a car's plate.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from redactcam.detect import PERSON_CLASSES
from redactcam.track import BoxEntry

from gomoveshift.config import DriveConfig
from gomoveshift.pipeline.photos import night_private_video

W, H, FRAMES, FPS = 1080, 1920, 60, 30.0

SHEEP_FACES = [(200, 900, 60, 50), (760, 1000, 70, 55)]
SHEEP_BODIES = [(150, 860, 320, 260), (700, 950, 330, 280)]
COTTAGE_WINDOW = (520, 300, 90, 80)
PERSON_FACE = (330, 1300, 50, 60)
PERSON_BODY = (280, 1250, 160, 560)
CLOSE_UP_FACE = (40, 1500, 200, 240)
PLATE = (820, 1700, 90, 30)

# The face model at the video threshold (0.15) sees all five faces; at the stills
# threshold only the human ones. The COCO model sees one person and two sheep.
STRONG_FACES = [PERSON_FACE, CLOSE_UP_FACE]
ANIMAL_CLASSES_SEEN = {18}  # sheep


def _scene_entries() -> dict:
    """redactcam's per-frame trace of the static scene: each face is its own track,
    detected every other frame (the face cadence) and flow-carried between."""
    tracks = [
        (1, "face", SHEEP_FACES[0]),
        (2, "face", SHEEP_FACES[1]),
        (3, "face", COTTAGE_WINDOW),
        (4, "face", PERSON_FACE),
        (5, "face", CLOSE_UP_FACE),
        (6, "plate", PLATE),
        (7, "person", PERSON_BODY),
    ]
    return {
        f: [
            BoxEntry(box, tid, cls, "detected" if f % 2 == 0 else "flow")
            for tid, cls, box in tracks
        ]
        for f in range(FRAMES)
    }


class _FakeYolo:
    """Stands in for ``redactcam.detect.YoloDetector``: what each model finds in every
    frame of the static scene, by model file and class filter."""

    def __init__(self, path, *_args, class_filter=None, **_kwargs):
        self.path, self.class_filter = Path(path), class_filter

    def detect(self, _frame, conf):
        if self.path.name == "face.onnx":
            return list(STRONG_FACES)
        if self.class_filter == PERSON_CLASSES:
            return [PERSON_BODY]
        if self.class_filter and ANIMAL_CLASSES_SEEN & set(self.class_filter):
            return list(SHEEP_BODIES)
        return []


def _fake_iter_frames(_source, **_kwargs):
    def frames():
        for _ in range(FRAMES):
            yield np.zeros((H, W, 3), dtype=np.uint8)

    return SimpleNamespace(fps=FPS, width=W, height=H, frame_count=FRAMES), frames()


@pytest.fixture
def render(monkeypatch, tmp_path):
    """Run ``_render_private_video`` on the stub scene; returns the evidence and the
    per-frame boxes the mask was built from."""
    import redactcam
    import redactcam.detect
    import redactcam.frames
    from redactcam import timeline as blur_timeline

    import gomoveshift.analysis as analysis
    import gomoveshift.config as config

    drive = DriveConfig(blur_tile_px=4096)  # one tile: the stub boxes are frame coords
    monkeypatch.setattr(config, "get_config", lambda: SimpleNamespace(drive=drive))
    for kind in ("face", "plate", "vehicle", "person"):
        name = "face.onnx" if kind == "face" else "coco.onnx"
        if kind == "plate":
            name = "plate.onnx"
        monkeypatch.setattr(analysis, f"resolve_{kind}_model", lambda _d, n=name: tmp_path / n)
    monkeypatch.setattr(blur_timeline, "probe_video", lambda _s: (FPS, FRAMES, W, H))

    def detect_and_track(_source, *, trace=None, **_kwargs):
        entries = _scene_entries()
        if trace is not None:
            trace["entries"] = entries
        boxes = {f: [e.box for e in es] for f, es in entries.items()}
        return boxes, FRAMES, 5 * FRAMES // 2, FRAMES // 2

    seen: dict = {}

    def build_timeline(frame_boxes, **_kwargs):
        seen["boxes"] = frame_boxes
        return object()

    monkeypatch.setattr(redactcam, "detect_and_track", detect_and_track)
    monkeypatch.setattr(blur_timeline, "build_timeline", build_timeline)
    monkeypatch.setattr(redactcam, "materialize_mask_video", lambda *_a, **_k: None)
    monkeypatch.setattr(redactcam, "apply_blur", lambda *_a, **_k: None)
    monkeypatch.setattr(night_private_video, "_verify_cabin_mask", lambda *_a, **_k: {})
    monkeypatch.setattr(redactcam.detect, "YoloDetector", _FakeYolo)
    monkeypatch.setattr(redactcam.frames, "iter_frames", _fake_iter_frames)

    source = tmp_path / "sheep.mp4"
    source.write_bytes(b"clip")

    def run():
        evidence = night_private_video._render_private_video(
            source, tmp_path / "out.mp4", tmp_path / "mask.mkv"
        )
        return evidence, seen["boxes"]

    return run


def _covered(boxes: list, target: tuple) -> bool:
    cx, cy = target[0] + target[2] / 2, target[1] + target[3] / 2
    return any(b[0] <= cx <= b[0] + b[2] and b[1] <= cy <= b[1] + b[3] for b in boxes)


def _own_box(boxes: list, target: tuple) -> bool:
    """The target's own box is in the mask (not merely covered by a bigger one)."""
    return tuple(target) in {tuple(b) for b in boxes}


def test_sheep_faces_and_a_cottage_are_not_blurred_on_a_phone_clip(render):
    _evidence, boxes = render()
    for frame in range(FRAMES):
        for target in (*SHEEP_FACES, COTTAGE_WINDOW):
            assert not _covered(boxes.get(frame, []), target), (frame, target)


def test_a_persons_face_a_close_up_face_and_a_plate_still_blur(render):
    _evidence, boxes = render()
    for frame in range(FRAMES):
        for target in (PERSON_FACE, CLOSE_UP_FACE, PLATE, PERSON_BODY):
            assert _own_box(boxes.get(frame, []), target), (frame, target)


def test_the_evidence_says_which_faces_were_dropped_and_why(render):
    evidence, _boxes = render()
    check = evidence["face_check"]
    assert check["dropped"] == {"on an animal": 2, "weak face with no person": 1}
    assert check["kept"] == {"on a person": 1, "face at the stills threshold": 1}


def test_no_model_to_check_with_keeps_every_face(render, monkeypatch, tmp_path):
    import gomoveshift.analysis as analysis

    monkeypatch.setattr(analysis, "resolve_person_model", lambda _d: None)
    evidence, boxes = render()
    for target in (*SHEEP_FACES, COTTAGE_WINDOW, PERSON_FACE, CLOSE_UP_FACE, PLATE):
        assert _own_box(boxes[0], target), target
    assert "every face kept" in evidence["face_check"]["error"]


# -- the decision on its own --------------------------------------------------------


def _clip_faces():
    from gomoveshift.pipeline.photos import clip_faces

    return clip_faces


def test_a_face_on_a_person_is_kept_even_beside_an_animal():
    """A shepherd holding a lamb, a rider on a horse: the person box wins."""
    cf = _clip_faces()
    look = cf.Look(persons=[PERSON_BODY], animals=[PERSON_BODY], faces=[])
    assert cf.verdict([(PERSON_FACE, look)]) == cf.KEPT_ON_PERSON


def test_a_strong_face_on_an_animal_is_still_dropped():
    """A sheep's face can score as high as a person's; the animal box decides."""
    cf = _clip_faces()
    look = cf.Look(persons=[], animals=[SHEEP_BODIES[0]], faces=[SHEEP_FACES[0]])
    assert cf.verdict([(SHEEP_FACES[0], look)]) == cf.DROPPED_ANIMAL


def test_a_check_that_cannot_run_keeps_every_face():
    cf = _clip_faces()
    entries = _scene_entries()

    def broken(_frames):
        raise RuntimeError("decoder died")

    boxes, report = cf.keep_corroborated_faces(entries, broken)
    assert boxes == {f: [e.box for e in es] for f, es in entries.items()}
    assert "decoder died" in report["error"]


def test_a_track_never_looked_at_is_kept():
    cf = _clip_faces()
    entries = _scene_entries()
    boxes, report = cf.keep_corroborated_faces(entries, lambda _frames: {})
    assert boxes == {f: [e.box for e in es] for f, es in entries.items()}
    assert report["kept"] == {cf.KEPT_UNCHECKED: 5}


def test_a_long_track_is_looked_at_on_a_bounded_spread_of_frames():
    cf = _clip_faces()
    entries = {f: [BoxEntry(PERSON_FACE, 1, "face", "detected")] for f in range(200)}
    looked = cf.face_tracks_to_look_at(entries)[1]
    frames = [f for f, _ in looked]
    assert len(frames) == cf.MAX_LOOKS_PER_TRACK
    assert frames[0] == 0 and frames[-1] == 199
