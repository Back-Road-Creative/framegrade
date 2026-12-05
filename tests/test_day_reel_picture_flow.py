"""Where the phone clip's stabilise and grade sit in a day reel's run: after the place
check, before the privacy render (so the text burned after never shakes); a photo
reel never goes through them; what they did is in the reel's evidence. Both fail
open: a host without libvidstab, or a step that fails, still renders and queues the
reel, with the clip as it was and the reason on the outcome line and in the receipt."""

from __future__ import annotations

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
    def render(source, output, mask, title=""):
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


#: ``ffmpeg -filters`` of a build without libvidstab: lut3d and the rest, no vidstab.
FILTERS_WITHOUT_VIDSTAB = """Filters:
 ... lut3d             V->V       Adjust colors using a 3D LUT.
 ... deshake           V->V       Stabilize shaky video.
 TSC scale             V->V       Scale the input video size and/or convert the image format.
"""


def _receipt(tmp_path):
    return json.loads(next((tmp_path / "state").rglob("day_reel_receipt.json")).read_text())


def test_an_ffmpeg_without_libvidstab_still_queues_the_graded_clip(tmp_path, monkeypatch):
    """The real prepare_phone_clip on a host whose ffmpeg lacks libvidstab: the clip
    is graded as shot, rendered and queued, and the reason is said and recorded."""
    probe = subprocess.run  # the plumbing's ffprobe fake (``_fake_ffprobe``)
    filters_asked = []

    def ffmpeg_without_vidstab(cmd, **kw):
        if Path(cmd[0]).name == "ffmpeg" and "-filters" in cmd:
            filters_asked.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, FILTERS_WITHOUT_VIDSTAB, "")
        if Path(cmd[0]).name == "ffmpeg":  # nothing may encode a vidstab pass
            raise AssertionError(f"unexpected ffmpeg run: {cmd}")
        return probe(cmd, **kw)

    monkeypatch.setattr(subprocess, "run", ffmpeg_without_vidstab)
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
    assert filters_asked, "the build was asked what it has"
    assert graded_from == [b"phone reel with gps tags"], "graded from the clip as shot"
    assert sources == [b"graded as shot"], "the render gets the graded clip"
    assert len(_rows(tmp_path)) == 3, "queued for Facebook, Instagram and YouTube"
    stabilise = _receipt(tmp_path)["evidence"]["picture"]["stabilise"]
    assert stabilise["applied"] is False and VIDSTAB_MISSING_REASON in stabilise["reason"]
    assert "not stabilised" in outcomes[0].reason and "libvidstab" in outcomes[0].reason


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
