"""Which faces a phone clip's tracker keeps: people's faces and plates, never animals or
buildings (owner, 2026-12-05: sheep faces and part of a cottage were blurred on a
standalone phone reel).

Blur itself is off (owner, 2026-12-05) and the private video is a plain copy
(``tests/test_night_private_video.py``); these pin the face decision in
``photos.clip_faces`` on its own. The scene is a static clip with two sheep, a cottage
window, a person, a close-up face with no body in frame, and a car's plate.
"""

from __future__ import annotations

from redactcam.track import BoxEntry

FRAMES = 60

SHEEP_FACES = [(200, 900, 60, 50), (760, 1000, 70, 55)]
SHEEP_BODIES = [(150, 860, 320, 260), (700, 950, 330, 280)]
COTTAGE_WINDOW = (520, 300, 90, 80)
PERSON_FACE = (330, 1300, 50, 60)
PERSON_BODY = (280, 1250, 160, 560)
CLOSE_UP_FACE = (40, 1500, 200, 240)
PLATE = (820, 1700, 90, 30)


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
