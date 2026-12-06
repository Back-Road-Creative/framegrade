"""``gomoveshift rehearse`` and ``gomoveshift drill``: exit codes, JSON reports, pending
drills listed, bad arguments refused, and each drill's own copy of the render."""

from __future__ import annotations

import json
import tempfile
from datetime import datetime, timezone
from types import SimpleNamespace

from gomoveshift.cli.handlers.rehearse import _in_copy, cmd_drill, cmd_rehearse
from gomoveshift.config import Config
from gomoveshift.publishing.rehearsal import drills


def _config() -> Config:
    cfg = Config()
    for platform in ("youtube", "instagram", "facebook"):
        setattr(cfg.drive, f"publishing_route_{platform}", "first_party")
    return cfg


NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _args(**kw):
    base = dict(day_link=None, data_root=None, render=None, start=NOW.isoformat(),
                drain_minute=None, json=True, fault=None, all=False, keep=False)  # fmt: skip
    base.update(kw)
    return SimpleNamespace(**base)


def test_rehearse_cli_prints_a_passing_json_report(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    assert cmd_rehearse(_args(), _config()) == 0
    assert list(tmp_path.iterdir()) == []  # the synthetic day is removed after the run
    report = json.loads(capsys.readouterr().out)
    assert report["schema"] == "gms.rehearsal/v1" and report["ok"] is True


def test_drill_cli_runs_unit_drills_and_lists_pending_ones(capsys, monkeypatch):
    assert cmd_drill(_args(fault="text_too_small_or_unbacked"), _config()) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["ok"] is True and shown["drills"][0]["verdict"] == "PASS"
    assert cmd_drill(_args(fault="photo_foreign_gps_ignored"), _config()) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["pending"] == ["photo_foreign_gps_ignored"]
    # #807 closed this gap (photo-post stories), so it passes now ...
    assert cmd_drill(_args(fault="story_missing_on_photo_post"), _config()) == 0
    capsys.readouterr()
    # ... and a drill that finds a gap still exits 1.
    gap = drills.Drill("a_gap", "a fault", "caught", unit=lambda work: (False, "not caught", ""))
    monkeypatch.setitem(drills.ALL, "a_gap", gap)
    assert cmd_drill(_args(fault="a_gap"), _config()) == 1
    shown = json.loads(capsys.readouterr().out)
    assert shown["ok"] is False and shown["drills"][0]["verdict"] == "FAIL"


def test_drill_cli_refuses_an_unknown_drill_or_a_copy_without_its_day(capsys):
    assert cmd_drill(_args(fault="no-such-drill"), _config()) == 2
    assert cmd_drill(_args(fault="control", data_root="/x"), _config()) == 2
    assert cmd_rehearse(_args(data_root="/x"), _config()) == 2
    assert cmd_rehearse(_args(start="2026-12-05T02:00:00"), _config()) == 2


def test_a_drill_reads_a_render_in_the_copy_from_its_own_copy(tmp_path):
    copy, mine = tmp_path / "copy", tmp_path / "work" / "receipt_red"
    (copy / "render").mkdir(parents=True)
    assert _in_copy(copy / "render" / "a.mp4", copy, mine) == mine / "render" / "a.mp4"
    assert _in_copy(tmp_path / "b.mp4", copy, mine) == tmp_path / "b.mp4"
