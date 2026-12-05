"""Where the phone clip's stabilise and grade sit in a day reel's run: after the place
check, before the privacy render (so the text burned after never shakes); a photo
reel never goes through them; what they did is in the reel's evidence; a host
without libvidstab holds the reel, and a failed step refuses it."""

from __future__ import annotations

import json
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


def test_no_libvidstab_holds_the_reel_and_says_so(tmp_path):
    def steps(source, work):
        raise StabilizeUnavailableError(VIDSTAB_MISSING_REASON)

    sources = []
    drive = FakeDrive({"day10.json": _request()})
    outcomes, _ = _run(tmp_path, drive, renderer=_rendering(sources), picture_steps=steps)
    assert [o.state for o in outcomes] == ["held"]
    assert "not stabilised" in outcomes[0].reason and "libvidstab" in outcomes[0].reason
    assert sources == [] and _rows(tmp_path) == [], "never rendered or queued unstabilised"
    again, _ = _run(tmp_path, drive, renderer=_rendering(sources), picture_steps=_steps([]))
    assert [o.state for o in again] == ["enqueued"], "held, not refused: tried again"


def test_a_failed_stabilise_or_grade_refuses_the_reel(tmp_path):
    def steps(source, work):
        raise RuntimeError("grade encode failed")

    sources = []
    outcomes, _ = _run(
        tmp_path, FakeDrive({"day10.json": _request()}),
        renderer=_rendering(sources), picture_steps=steps,
    )  # fmt: skip
    assert [o.state for o in outcomes] == ["refused"]
    assert "stabilise/grade failed: grade encode failed" in outcomes[0].reason
    assert sources == [] and _rows(tmp_path) == []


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
