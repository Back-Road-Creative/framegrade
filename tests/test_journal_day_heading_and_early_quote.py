"""journal-day: a reel flag error stops the run before any work or site save, and
``--retitle`` changes only a kept draft's heading (no model call)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers import journal_day as jd
from gomoveshift.journal_day import build, site, transcripts


def _args(tmp_path, **kw):
    base = {
        "photos": str(tmp_path / "photos"),
        "notes": [],
        "facts": None,
        "out": str(tmp_path / "out"),
        "trip": "ireland-2026-11",
        "day": 15,
        "heading": None,
        "apply": False,
        "reel_quote": None,
        "reel_quote_source": None,
        "reel_video": None,
        "reel_stills": None,
        "retitle": None,
        "replace": False,
        "origin": "https://example.invalid",
    }
    base.update(kw)
    return SimpleNamespace(**base)


def _boom(name):
    def fail(*a, **k):
        raise AssertionError(f"{name} must not run")

    return fail


@pytest.mark.parametrize("apply", [False, True])
def test_a_quote_without_its_source_stops_before_any_work_or_save(
    tmp_path, monkeypatch, apply, capsys
):
    monkeypatch.setattr(jd, "_photos_from_drive", _boom("_photos_from_drive"))
    monkeypatch.setattr(transcripts, "day_notes", _boom("day_notes"))
    monkeypatch.setattr(build, "run", _boom("build.run"))
    monkeypatch.setattr(site, "publish", _boom("site.publish"))
    args = _args(tmp_path, apply=apply, reel_quote="There's hope with the sea.")
    assert jd.cmd_journal_day(args) == 2
    assert "--reel-quote needs --reel-quote-source" in capsys.readouterr().out


def test_stills_and_a_video_together_stop_before_any_work(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(jd, "_photos_from_drive", _boom("_photos_from_drive"))
    args = _args(tmp_path, reel_stills=["a.jpg"], reel_video=tmp_path / "r.mp4")
    assert jd.cmd_journal_day(args) == 2
    assert "give one reel, not two" in capsys.readouterr().out


# --- --retitle ---------------------------------------------------------------


def _saved_day(tmp_path, heading="Old heading"):
    out = tmp_path / "out"
    picks = out / "2026-11-30 post picks"
    picks.mkdir(parents=True)
    (picks / "post.txt").write_text(f"# {heading}\n\n[photo 1]\nWords here.\n", encoding="utf-8")
    (picks / "review.json").write_text(
        json.dumps({"changes": [["+", heading], ["=", "Words here."]], "warnings": []}),
        encoding="utf-8",
    )
    (out / "run.json").write_text(
        json.dumps({"day": 15, "draft": {"heading": heading, "paragraphs": []}}), encoding="utf-8"
    )
    return out


def _no_model(monkeypatch):
    monkeypatch.setattr(build, "run", _boom("build.run"))
    monkeypatch.setattr(site, "publish", _boom("site.publish"))
    monkeypatch.setattr(jd, "_build", _boom("_build"))


def test_retitle_replaces_the_heading_everywhere_without_the_model(tmp_path, monkeypatch, capsys):
    _no_model(monkeypatch)
    out = _saved_day(tmp_path)
    args = _args(tmp_path, retitle="New heading")
    assert jd.cmd_journal_day(args) == 0
    picks = _picks(out)
    lines = (picks / "post.txt").read_text(encoding="utf-8").split("\n")
    assert lines[0] == "# New heading" and "Words here." in lines
    assert json.loads((out / "run.json").read_text())["draft"]["heading"] == "New heading"
    review = json.loads((picks / "review.json").read_text())
    assert review["changes"][0] == ["+", "New heading"]
    assert "New heading" in capsys.readouterr().out


def test_retitle_without_a_kept_draft_is_an_error(tmp_path, monkeypatch, capsys):
    _no_model(monkeypatch)
    (tmp_path / "out").mkdir()
    assert jd.cmd_journal_day(_args(tmp_path, retitle="New")) == 2
    assert "--retitle" in capsys.readouterr().out


def test_retitle_refuses_an_empty_heading(tmp_path, monkeypatch, capsys):
    _no_model(monkeypatch)
    _saved_day(tmp_path)
    assert jd.cmd_journal_day(_args(tmp_path, retitle="   ")) == 2


def test_retitle_with_apply_saves_the_kept_draft(tmp_path, monkeypatch):
    _no_model(monkeypatch)
    out = _saved_day(tmp_path)
    (out / "captions.json").write_text(json.dumps({"alts": {}, "place": {}}))
    seen = {}

    def publish(client, trip, day, picks, **kw):
        seen["post"] = (Path(picks) / "post.txt").read_text(encoding="utf-8")
        return {"draft": True, "photos": 1}

    monkeypatch.setattr(site, "publish", publish)
    monkeypatch.setattr(jd, "journal_secret", lambda: "s")
    monkeypatch.setattr(jd, "_hand_over_captions", lambda *a, **k: 0)
    assert jd.cmd_journal_day(_args(tmp_path, retitle="New heading", apply=True, replace=True)) == 0
    assert seen["post"].startswith("# New heading\n")


def test_parser_accepts_retitle(tmp_path):
    from gomoveshift.cli.parser import _build_parser

    a = _build_parser().parse_args(
        ["journal-day", str(tmp_path), "--notes", "n.txt", "--retitle", "A new heading"]
    )
    assert a.retitle == "A new heading"


def _picks(out):
    """The one picks folder a build wrote (named by the day's date)."""
    (folder,) = out.glob("* post picks")
    return folder
