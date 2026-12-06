"""Where the phone clip's stabilise and grade sit in a day reel's run: after the place
check, before the privacy render (so the text burned after never shakes); a photo
reel never goes through them; what they did is in the reel's evidence. Both fail
open: a host without libvidstab, or a step that fails, still renders and queues the
reel, with the clip as it was and the reason on the outcome line and in the receipt."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

from gomoveshift.pipeline.stabilize import VIDSTAB_MISSING_REASON, StabilizeUnavailableError
from gomoveshift.publishing import day_reels
from tests.test_day_reel_photo_plan import _drop, _plan_renderer
from tests.test_day_reels import (  # noqa: F401 -- the autouse fixtures apply here too
    FakeDrive,
    _fake_ffprobe,
    _request,
    _rows,
    _run,
    flag_without_a_font,
)

RECORD = {"stabilise": {"applied": True, "reason": ""}, "grade": {"applied": False}}


def _steps(seen):
    def steps(source, work):
        seen.append(Path(source).read_bytes())
        Path(work).mkdir(parents=True, exist_ok=True)
        ready = Path(work) / "ready.mp4"
        ready.write_bytes(b"stabilised and graded")
        return ready, RECORD

    return steps


def _rendering(sources):
    def render(source, output, mask, title="", **_shown):
        sources.append(Path(source).read_bytes())
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 3}

    return render


def test_the_privacy_render_gets_the_stabilised_graded_clip(tmp_path):
    seen, sources = [], []
    outcomes, _ = _run(
        tmp_path, FakeDrive({"day10.json": _request()}),
        renderer=_rendering(sources), picture_steps=_steps(seen),
    )  # fmt: skip
    assert [o.state for o in outcomes] == ["enqueued"], outcomes
    assert seen == [b"phone reel with gps tags"], "the steps get the clip as shot"
    assert sources == [b"stabilised and graded"], "the render gets what they made"
    receipt = json.loads(next((tmp_path / "state").rglob("day_reel_receipt.json")).read_text())
    assert receipt["evidence"]["picture"] == RECORD
    assert receipt["evidence"]["masked_frames"] == 3
    assert not list((tmp_path / "state").rglob("ready.mp4")), "the intermediate is removed"


def _receipt(tmp_path):
    return json.loads(next((tmp_path / "state").rglob("day_reel_receipt.json")).read_text())


class _UnreadableDecode:
    """An ffmpeg decode of a clip it cannot read: no frames, an error, rc 1."""

    def __init__(self, argv, **kw):
        self.argv = argv
        self.stdout = io.BytesIO(b"")
        self.stderr = io.BytesIO(b"Invalid data found when processing input")
        self.stdin = io.BytesIO()

    def wait(self, timeout=None):
        return 1

    def poll(self):
        return 1

    def kill(self):
        pass


def test_a_clip_the_stabiliser_cannot_read_still_queues_the_graded_clip(tmp_path, monkeypatch):
    """The real prepare_phone_clip and the real OpenCV stabiliser through the queue:
    no vidstab is asked for or run, and a clip it cannot read is graded as shot,
    rendered and queued, with the reason said and recorded."""
    probe = subprocess.run  # the plumbing's ffprobe fake (``_fake_ffprobe``)
    ran, decoded = [], []

    def no_vidstab(cmd, **kw):
        ran.append(cmd)
        assert not any("vidstab" in str(a) for a in cmd), f"vidstab run: {cmd}"
        return probe(cmd, **kw)

    def decode(argv, **kw):
        assert not any("vidstab" in str(a) for a in argv), f"vidstab run: {argv}"
        decoded.append(argv)
        return _UnreadableDecode(argv, **kw)

    monkeypatch.setattr(subprocess, "run", no_vidstab)
    monkeypatch.setattr(subprocess, "Popen", decode)
    graded_from = []

    def grade(source, work):
        graded_from.append(Path(source).read_bytes())
        out = Path(work) / "graded.mp4"
        out.write_bytes(b"graded as shot")
        return out, {"applied": True, "reason": ""}

    monkeypatch.setattr(day_reels, "grade_phone_clip", grade)
    sources = []
    drive = FakeDrive({"day10.json": _request()})
    outcomes, _ = _run(
        tmp_path, drive, renderer=_rendering(sources),
        picture_steps=day_reels.prepare_phone_clip,
    )  # fmt: skip
    assert [o.state for o in outcomes] == ["enqueued"], outcomes
    assert decoded and "rawvideo" in decoded[0], "the OpenCV stabiliser tried to decode it"
    assert not any("-filters" in cmd for cmd in ran), "no ffmpeg build check is needed"
    assert graded_from == [b"phone reel with gps tags"], "graded from the clip as shot"
    assert sources == [b"graded as shot"], "the render gets the graded clip"
    assert len(_rows(tmp_path)) == 3, "queued for Facebook, Instagram and YouTube"
    stabilise = _receipt(tmp_path)["evidence"]["picture"]["stabilise"]
    assert stabilise["applied"] is False and "Invalid data found" in stabilise["reason"]
    assert "not stabilised" in outcomes[0].reason


def test_picture_steps_that_fail_outright_queue_the_clip_as_shot(tmp_path):
    for error in (StabilizeUnavailableError(VIDSTAB_MISSING_REASON), RuntimeError("grade broke")):
        here = tmp_path / type(error).__name__

        def steps(source, work, error=error):
            raise error

        sources = []
        outcomes, _ = _run(
            here, FakeDrive({"day10.json": _request()}),
            renderer=_rendering(sources), picture_steps=steps,
        )  # fmt: skip
        assert [o.state for o in outcomes] == ["enqueued"], outcomes
        assert sources == [b"phone reel with gps tags"], "rendered as shot"
        assert "phone clip used as shot" in outcomes[0].reason and str(error) in outcomes[0].reason
        assert _receipt(here)["evidence"]["picture"] == {"failed": str(error)}


def test_a_photo_reel_is_never_stabilised_or_graded_again(tmp_path):
    inbox, _plan = _drop(tmp_path)
    seen, sources, rendered = [], [], []

    def render(source, output, mask, **shown):
        sources.append(Path(source).name)
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 1}

    outcomes, _ = _run(
        tmp_path, day_reels.LocalInbox(inbox), renderer=render,
        photo_reel_renderer=_plan_renderer(rendered), picture_steps=_steps(seen),
        stills_place_check=lambda gps, place: ("County Cork", ""),
    )  # fmt: skip
    assert [o.state for o in outcomes] == ["enqueued"], outcomes
    assert seen == [] and sources == ["photo-reel.mp4"]
    receipt = json.loads(next((tmp_path / "state").rglob("day_reel_receipt.json")).read_text())
    assert "picture" not in receipt["evidence"]
