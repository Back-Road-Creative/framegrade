"""Faces on a phone clip or timelapse blur only when something says they are a person's.

The video face settings (``blur_face_conf`` 0.15 with ``blur_face_confirm_min_detections``
2) were tuned on forward-facing drive footage. At 0.15 the YOLO face model fires on stone
walls, foliage and shadows (docs/pipeline/62), and what keeps those hits out of the mask
is persistence: on a moving camera such a hit "fires once at a spot the camera has moved
past by the next sample", so it never gets its second detection. A phone clip or a
timelapse barely moves. A wall, a window or an animal's face stays where it was, is
detected again on every sample, and is confirmed within an eighth of a second, so the
mask blurs it for the whole clip. The face model is also single-class with no notion of
a person, so a sheep's face is a face to it; plates got a vehicle check for the same kind
of misfire (#688), faces never got one.

So on this route each confirmed FACE track is checked against what is around it, on the
frames where it was detected (at most ``MAX_LOOKS_PER_TRACK`` of them):

* on a person (COCO person box, padded, at ``PERSON_CORROBORATION_CONF``): kept;
* else on an animal (COCO bird..giraffe at ``ANIMAL_VETO_CONF``) on at least half the
  looks: dropped;
* else re-found by the face model at the stills threshold (``face_filter.FACE_CONF``,
  the photo path's contract) on any look: kept;
* else dropped (a low-confidence face with no person: the wall/window case).

Plates, vehicle cabins and whole-person boxes are untouched. It fails closed: a track
that could not be looked at, or a check that could not run at all, keeps its boxes.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping

logger = logging.getLogger(__name__)

#: COCO class ids of animals: bird, cat, dog, horse, sheep, cow, elephant, bear, zebra,
#: giraffe. A face the face model finds on one of these is an animal's face.
ANIMAL_CLASSES = frozenset(range(14, 24))
#: Person boxes here only VOUCH for a face (they blur nothing), so the bar is lower than
#: the whole-person blur's ``blur_person_conf``: a lower bar keeps more faces.
PERSON_CORROBORATION_CONF = 0.25
#: An animal box takes a face away, so its bar is the stricter one: fewer vetoes.
ANIMAL_VETO_CONF = 0.4
#: A person box is grown by this share of its size before a face centre is tested
#: against it (a head at the edge of a loose box still counts).
PERSON_PAD_FRAC = 0.1
#: Bounds the cost of a long track: its detections are looked at evenly spaced.
MAX_LOOKS_PER_TRACK = 12

KEPT_ON_PERSON = "on a person"
KEPT_STILLS_CONF = "face at the stills threshold"
KEPT_UNCHECKED = "not checked"
DROPPED_ANIMAL = "on an animal"
DROPPED_NO_PERSON = "weak face with no person"
KEPT = frozenset({KEPT_ON_PERSON, KEPT_STILLS_CONF, KEPT_UNCHECKED})


class ClipFaceCheckUnavailableError(RuntimeError):
    """The check could not run (a model did not resolve): every face is kept."""


@dataclass(frozen=True)
class Look:
    """What one frame shows around a face: COCO person and animal boxes, and the face
    model's boxes at the stills threshold. ``(x, y, w, h)`` native pixels."""

    persons: list = field(default_factory=list)
    animals: list = field(default_factory=list)
    faces: list = field(default_factory=list)


def _centre(box) -> tuple:
    return box[0] + box[2] / 2.0, box[1] + box[3] / 2.0


def _inside(point: tuple, box, pad_frac: float = 0.0) -> bool:
    x, y, w, h = box[0], box[1], box[2], box[3]
    px, py = pad_frac * w, pad_frac * h
    return x - px <= point[0] <= x + w + px and y - py <= point[1] <= y + h + py


def _spread(frames: list, limit: int) -> list:
    """At most ``limit`` of ``frames``, evenly spaced, first and last included."""
    if len(frames) <= limit:
        return list(frames)
    step = (len(frames) - 1) / (limit - 1)
    return sorted({frames[round(i * step)] for i in range(limit)})


def face_tracks_to_look_at(entries: Mapping[int, list]) -> dict:
    """``{track_id: [(frame, box), ...]}``: each face track's detected frames, spread."""
    detected: dict = {}
    for frame, boxes in entries.items():
        for e in boxes:
            if e.cls == "face" and e.source == "detected":
                detected.setdefault(e.track_id, []).append((int(frame), e.box))
    out = {}
    for tid, hits in detected.items():
        hits.sort(key=lambda fb: fb[0])
        frames = _spread([f for f, _ in hits], MAX_LOOKS_PER_TRACK)
        by_frame = dict(hits)
        out[tid] = [(f, by_frame[f]) for f in frames]
    return out


def verdict(looks: Iterable[tuple]) -> str:
    """Why one face track is kept or dropped, from ``(face_box, Look | None)`` pairs."""
    seen = [(box, look) for box, look in looks if look is not None]
    if not seen:
        return KEPT_UNCHECKED
    centres = [(_centre(box), box, look) for box, look in seen]
    if any(any(_inside(c, p, PERSON_PAD_FRAC) for p in look.persons) for c, _, look in centres):
        return KEPT_ON_PERSON
    on_animal = sum(1 for c, _, look in centres if any(_inside(c, a) for a in look.animals))
    if on_animal and on_animal >= math.ceil(len(centres) / 2):
        return DROPPED_ANIMAL
    for c, box, look in centres:
        if any(_inside(c, f) or _inside(_centre(f), box) for f in look.faces):
            return KEPT_STILLS_CONF
    return DROPPED_NO_PERSON


def keep_corroborated_faces(
    entries: Mapping[int, list], look_at: Callable[[set], Mapping[int, Look]]
) -> tuple[dict, dict]:
    """``(frame_boxes, report)``: ``entries`` (redactcam's per-frame ``BoxEntry`` trace)
    with every face track that is not a person's taken out, and what was decided.

    ``look_at(frames)`` returns a :class:`Look` for each frame it could read. If it
    raises, nothing is taken out (fail closed: over-blur, never under-blur)."""
    tracks = face_tracks_to_look_at(entries)
    report: dict = {"face_tracks": len(tracks), "dropped": {}, "kept": {}}
    dropped: set = set()
    if tracks:
        wanted = {f for hits in tracks.values() for f, _ in hits}
        try:
            looks = look_at(wanted)
        except Exception as exc:  # noqa: BLE001 -- fail closed: every face stays blurred
            logger.warning("clip face check could not run, every face kept: %s", exc)
            report["error"] = f"{type(exc).__name__}: {exc}"
            looks = None
        if looks is not None:
            for tid, hits in tracks.items():
                why = verdict((box, looks.get(f)) for f, box in hits)
                side = "kept" if why in KEPT else "dropped"
                report[side][why] = report[side].get(why, 0) + 1
                if side == "dropped":
                    dropped.add(tid)
    frame_boxes = {
        int(f): [e.box for e in es if not (e.cls == "face" and e.track_id in dropped)]
        for f, es in entries.items()
    }
    report["dropped_tracks"] = len(dropped)
    return frame_boxes, report


def frame_looker(source: Path, drive) -> Callable[[set], dict]:
    """``look_at`` for :func:`keep_corroborated_faces` on ``source``: the COCO model (the
    person model, also used for the vehicle cabin) and the face model, read once per
    wanted frame. Raises :class:`ClipFaceCheckUnavailableError` when either does not resolve."""
    from ...analysis import resolve_face_model, resolve_person_model
    from .face_filter import FACE_CONF

    coco_path = resolve_person_model(drive)
    face_path = resolve_face_model(drive)
    if coco_path is None or face_path is None:
        raise ClipFaceCheckUnavailableError("the COCO or face model did not resolve")

    def look_at(frames: set) -> dict:
        from contextlib import closing

        from redactcam.detect import (
            PERSON_CLASSES,
            FrameMemo,
            YoloDetector,
            detect_shared,
            detect_tiled,
            frame_tiles,
        )
        from redactcam.frames import iter_frames

        # The same session parameters detect_and_track builds its detectors with.
        persons = YoloDetector(Path(coco_path), 640, 0.45, 0.0, class_filter=PERSON_CLASSES)
        animals = YoloDetector(Path(coco_path), 640, 0.45, 0.0, class_filter=ANIMAL_CLASSES)
        faces = YoloDetector(Path(face_path), 640, 0.45, 0.0)
        out: dict = {}
        last = max(frames)
        tiles = None
        _meta, stream = iter_frames(source, decode="cv2")
        with closing(stream):
            for idx, frame in enumerate(stream):
                if idx > last:
                    break
                if idx not in frames:
                    continue
                if tiles is None:
                    h, w = frame.shape[:2]
                    tiles = frame_tiles(w, h, drive.blur_tile_px, drive.blur_tile_overlap)
                memo = FrameMemo()
                out[idx] = Look(
                    persons=detect_shared(persons, frame, PERSON_CORROBORATION_CONF, memo),
                    animals=detect_shared(animals, frame, ANIMAL_VETO_CONF, memo),
                    faces=detect_tiled(frame, faces, FACE_CONF, tiles, memo),
                )
        return out

    return look_at
