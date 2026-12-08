"""The journal-day preview shows the FINISHED reel, and only that reel can be handed over."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from _reel_preview_helpers import fake_finished_render, preview_reel

from gomoveshift.cli.handlers import day_reels as dr_cli
from gomoveshift.cli.handlers import journal_day as jd
from gomoveshift.journal_day import build, preview
from gomoveshift.journal_day import reel_preview as rp
from gomoveshift.publishing import day_reels

TRIP = "ireland-2026-11"


@pytest.fixture
def day(tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    (out / "captions.json").write_text(json.dumps({"instagram": {"caption": "Day 15."}}))
    (out / "run.json").write_text(json.dumps({"photos": [], "draft": {"country": "Ireland"}}))
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"raw mixed reel")
    inbox = tmp_path / "inbox"
    monkeypatch.setattr(dr_cli, "local_inbox_dir", lambda: inbox)
    args = SimpleNamespace(
        trip=TRIP, day=15, reel_video=video, reel_title="Day 15 Recap",
        reel_place="County Donegal", recording_date="2026-11-30", no_used_ledger=True,
    )  # fmt: skip
    return SimpleNamespace(out=out, video=video, inbox=inbox, args=args)


def _page(out: Path) -> str:
    # write_preview needs a result; the reel block is what is under test
    result = SimpleNamespace(draft=None, errors=[], warnings=[], draft_status="")
    preview.write_preview(
        out / "preview.html", result=result, photos=[], caps={}, trip=TRIP, day=15
    )
    return (out / "preview.html").read_text(encoding="utf-8")


def test_the_preview_renders_the_finished_reel_from_the_queues_inputs(day):
    calls = []
    record = preview_reel(day.args, day.out, fake_finished_render(calls))
    assert record["status"] == "finished"
    (call,) = calls
    assert call["title"] == "Day 15 Recap" and call["place"] == "County Donegal"
    assert call["country"] == "Ireland" and call["source"] == day.video
    assert (day.out / "reel-preview" / "short_01.mp4").read_bytes() == b"finished reel"
    assert json.loads((day.out / "reel-preview.json").read_text())["inputs"]["title"] == (
        "Day 15 Recap"
    )


def test_the_page_links_the_finished_file_and_lists_what_is_burned(day):
    record = preview_reel(day.args, day.out)
    _page(day.out)
    rp.apply(day.out, record)
    text = (day.out / "preview.html").read_text(encoding="utf-8")
    assert "<video controls" in text and "reel-preview/short_01.mp4" in text
    assert "Day 15 Recap" in text and "County Donegal" in text and "Ireland" in text
    assert "gomoveshift.com" in text and "NOT APPROVABLE" not in text
    assert "Ready to look over" in text


def test_a_reel_that_could_not_be_rendered_is_marked_not_approvable(day):
    def boom(source, out_dir, **kw):
        raise day_reels.StandaloneRenderError("the title does not fit")

    record = preview_reel(day.args, day.out, boom)
    assert record["status"] == "not-finished"
    _page(day.out)
    rp.apply(day.out, record)
    text = (day.out / "preview.html").read_text(encoding="utf-8")
    assert "NOT THE FINISHED VERSION: NOT APPROVABLE" in text
    assert "the title does not fit" in text and "<video" not in text
    assert "Not approvable: the reel is not the finished version" in text


def test_a_reel_given_only_as_a_drive_id_is_marked_not_approvable(day):
    _page(day.out)
    rp.apply(day.out, None, why="Drive file")
    text = (day.out / "preview.html").read_text(encoding="utf-8")
    assert "NOT APPROVABLE" in text and "Drive file" in text


def test_the_hand_over_refuses_a_reel_the_preview_never_rendered(day, capsys):
    assert jd._hand_over_reel(build, day.args, day.out) == 4
    assert "not handed over" in capsys.readouterr().out
    assert not day.inbox.exists() or not list(day.inbox.iterdir())


def test_the_hand_over_refuses_a_not_finished_preview(day, capsys):
    def boom(source, out_dir, **kw):
        raise day_reels.StandaloneRenderError("no render")

    preview_reel(day.args, day.out, boom)
    assert jd._hand_over_reel(build, day.args, day.out) == 4
    assert "not the finished version" in capsys.readouterr().out
    assert not day.inbox.exists() or not list(day.inbox.iterdir())


@pytest.mark.parametrize("change", ["video", "title", "place", "file"])
def test_the_hand_over_refuses_a_reel_that_changed_after_the_preview(day, capsys, change):
    preview_reel(day.args, day.out)
    if change == "video":
        day.video.write_bytes(b"another mix")
    elif change == "title":
        day.args.reel_title = "Day 15 Other"
    elif change == "place":
        day.args.reel_place = "County Kerry"
    else:
        (day.out / "reel-preview" / "short_01.mp4").write_bytes(b"swapped")
    assert jd._hand_over_reel(build, day.args, day.out) == 4
    assert not day.inbox.exists() or not list(day.inbox.iterdir())


def test_the_request_carries_the_previewed_inputs_digest(day):
    record = preview_reel(day.args, day.out)
    assert jd._hand_over_reel(build, day.args, day.out) == 0
    doc = json.loads((day.inbox / f"{TRIP}-day15.json").read_text())
    assert doc["preview_inputs_sha256"] == record["inputs_sha256"]
    request = day_reels.parse_request("r.json", json.dumps(doc))
    assert request.preview_inputs_sha256 == record["inputs_sha256"]


def test_parse_request_refuses_a_malformed_preview_digest():
    doc = {
        "schema": day_reels.REQUEST_SCHEMA, "video_file_id": "1-XmsePdmWUzVZ5EVTXZbzet",
        "caption": "Up on the ridge. #Ireland", "recording_date": "2026-11-25",
        "preview_inputs_sha256": "abc",
    }  # fmt: skip
    with pytest.raises(ValueError, match="preview_inputs_sha256"):
        day_reels.parse_request("r.json", json.dumps(doc))


def test_the_report_step_puts_the_finished_reel_in_the_page(day, monkeypatch, capsys):
    monkeypatch.setattr(day_reels, "render_standalone_clip", fake_finished_render())
    _page(day.out)
    result = SimpleNamespace(errors=[], draft=object())
    jd._preview_reel(build, day.args, day.out, result)
    text = (day.out / "preview.html").read_text(encoding="utf-8")
    assert "reel-preview/short_01.mp4" in text and "finished render" in capsys.readouterr().out
    assert jd._hand_over_reel(build, day.args, day.out) == 0  # what was previewed, handed over


def test_the_report_step_marks_a_render_that_raised_not_approvable(day, monkeypatch, capsys):
    def boom(*a, **k):
        raise day_reels.StandaloneRenderError("flag missing")

    monkeypatch.setattr(day_reels, "render_standalone_clip", boom)
    _page(day.out)
    jd._preview_reel(build, day.args, day.out, SimpleNamespace(errors=[], draft=object()))
    assert "NOT APPROVABLE" in (day.out / "preview.html").read_text(encoding="utf-8")
    assert jd._hand_over_reel(build, day.args, day.out) == 4
