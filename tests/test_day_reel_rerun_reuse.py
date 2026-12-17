"""A day run again after the owner rejects a preview redoes nothing already done: the same
photo reel plan keeps its hand-over, and a reel already rendered from the same inputs is
not rendered again."""

from __future__ import annotations

import json

import pytest

from gomoveshift.journal_day import build
from gomoveshift.pipeline.photos import reel_plan as rp
from gomoveshift.publishing import day_reels
from tests.test_day_reel_photo_plan import (  # noqa: F401 -- the autouse fixtures apply here too
    CAPTION,
    DAY_10,
    REEL_ID,
    _drop,
    _fake_ffprobe,
    _plan_renderer,
    _run,
    _stills,
    flag_without_a_font,
    phone_clip_as_shot,
)


def _handover(tmp_path, inbox, *, seconds=0.4, state_dir=None):
    """What a second journal-day run does: plan the same stills again, hand the reel over."""
    out = tmp_path / "day"
    doc = rp.make_plan(
        _stills(tmp_path / "originals"), out / build.REEL_STILLS_DIR, seconds=seconds, fps=10,
        quote="", allow_low_quality=True,
    )  # fmt: skip
    plan = rp.write_plan(doc, out / build.REEL_PLAN_NAME)
    return day_reels.drop_local_photo_reel(
        inbox, plan, out / build.REEL_STILLS_DIR, reel_id=REEL_ID, caption=CAPTION,
        recording_date="2026-11-25", journal_url=DAY_10, state_dir=state_dir,
    )  # fmt: skip


def _snapshot(inbox):
    return {
        str(p.relative_to(inbox)): (p.stat().st_ino, p.stat().st_mtime_ns)
        for p in sorted(inbox.rglob("*"))
        if p.is_file()
    }


def test_handing_over_the_same_plan_again_keeps_the_existing_hand_over(tmp_path):
    inbox, _plan = _drop(tmp_path)
    before = _snapshot(inbox)
    request = _handover(tmp_path, inbox)
    assert request == inbox / f"{REEL_ID}.json"
    assert _snapshot(inbox) == before  # same files, same inodes, same mtimes
    assert not [p for p in inbox.iterdir() if p.name.startswith(".")]


def test_a_changed_plan_not_yet_queued_replaces_the_hand_over(tmp_path):
    inbox, _plan = _drop(tmp_path)
    first = json.loads((inbox / f"{REEL_ID}.json").read_text())["reel_plan_sha256"]
    _handover(tmp_path, inbox, seconds=0.5, state_dir=tmp_path / "state")
    second = json.loads((inbox / f"{REEL_ID}.json").read_text())["reel_plan_sha256"]
    assert second != first
    folder = inbox / f"{REEL_ID}{day_reels.PHOTO_REEL_SUFFIX}"
    assert rp.sha256_file(folder / rp.PLAN_NAME) == second


def test_a_changed_plan_for_a_reel_already_queued_is_refused(tmp_path):
    inbox, _plan = _drop(tmp_path)
    outcomes, _ = _run(
        tmp_path, day_reels.LocalInbox(inbox), photo_reel_renderer=_plan_renderer([]),
        stills_place_check=lambda gps, place: ("County Cork", ""),
    )  # fmt: skip
    assert [o.state for o in outcomes] == ["enqueued"], outcomes
    with pytest.raises(ValueError, match="already handed over"):
        _handover(tmp_path, inbox, seconds=0.5, state_dir=tmp_path / "state")
    with pytest.raises(ValueError, match="already handed over"):
        _handover(tmp_path, inbox, seconds=0.5)  # no state to ask: never replaced blind


def _pass(tmp_path, inbox, rendered, privacy_calls, place="County Cork"):
    def privacy(source, output, mask, **shown):
        privacy_calls.append(shown)
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 1}

    return _run(
        tmp_path, day_reels.LocalInbox(inbox), renderer=privacy,
        photo_reel_renderer=_plan_renderer(rendered),
        stills_place_check=lambda gps, place_: (place, ""),
    )  # fmt: skip


def _forget_ledger(tmp_path):
    """A pass that held (or was cut short) leaves no ledger: the next hour runs it again."""
    for entry in (tmp_path / "state" / "requests").glob("*.json"):
        entry.unlink()


def test_a_second_pass_over_a_rendered_reel_with_the_same_inputs_renders_nothing(tmp_path):
    inbox, _plan = _drop(tmp_path)
    rendered, privacy_calls = [], []
    _pass(tmp_path, inbox, rendered, privacy_calls)
    work = next((tmp_path / "state" / "reels").iterdir())
    first_output = (work / day_reels.RENDER_NAME).read_bytes()
    assert len(rendered) == 1 and len(privacy_calls) == 1
    _forget_ledger(tmp_path)
    outcomes, _ = _pass(tmp_path, inbox, rendered, privacy_calls)
    assert len(rendered) == 1 and len(privacy_calls) == 1, "the finished render was reused"
    assert outcomes[0].state != "refused", outcomes
    assert (work / day_reels.RENDER_NAME).read_bytes() == first_output


def test_a_second_pass_with_different_inputs_renders_again(tmp_path):
    inbox, _plan = _drop(tmp_path)
    rendered, privacy_calls = [], []
    _pass(tmp_path, inbox, rendered, privacy_calls)
    _forget_ledger(tmp_path)
    _pass(tmp_path, inbox, rendered, privacy_calls, place="County Kerry")  # a changed input
    assert len(privacy_calls) == 2 and privacy_calls[1]["place"] == "County Kerry"


def test_a_damaged_render_record_renders_again(tmp_path):
    inbox, _plan = _drop(tmp_path)
    rendered, privacy_calls = [], []
    _pass(tmp_path, inbox, rendered, privacy_calls)
    work = next((tmp_path / "state" / "reels").iterdir())
    (work / day_reels.RENDER_INPUTS_NAME).write_text("{not json")
    _forget_ledger(tmp_path)
    _pass(tmp_path, inbox, rendered, privacy_calls)
    assert len(privacy_calls) == 2
