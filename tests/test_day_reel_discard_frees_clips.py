"""A discarded reel never went out: its clips must not stay in the used-media
ledger, or another day's reel made from them is refused as "already went out"."""

from __future__ import annotations

from types import SimpleNamespace

from gomoveshift.journal_day import used_media as um
from gomoveshift.publishing import day_reel_gate


def test_a_local_reels_project_names_its_ledger_use():
    assert um.reel_use("day-reel-ireland-2026-11-day9") == "reel:ireland-2026-11/day-9"
    assert um.reel_use("day-reel-1-XmsePdmWUzVZ5EVTXZbzet") == ""  # a Drive reel
    assert um.reel_use("short-ireland-day9") == ""


def _discard(tmp_path, monkeypatch, project, cancelled):
    from gomoveshift.cli.handlers import day_reels as handler
    from gomoveshift.cli.parser import _build_parser

    def fake(conn, name, *, evidence, now):
        if cancelled is None:
            raise ValueError(f"{name} already started on youtube#1; nothing discarded")
        return cancelled

    monkeypatch.setattr(day_reel_gate, "discard", fake)
    args = _build_parser().parse_args(["day-reels", "discard", "--project", project])
    config = SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path / "queue")))
    return handler.cmd_day_reels(args, config)


def _ledger(tmp_path, monkeypatch):
    path = tmp_path / "used.sqlite"
    monkeypatch.setenv(um.ENV, str(path))
    with um.UsedMedia(path) as ledger:
        ledger.record(0x1234, "reel:ireland-2026-11/day-9", "reel.mp4")
        ledger.record(0x5678, "reel:ireland-2026-11/day-8", "older.mp4")
    return path


def _uses(path):
    with um.UsedMedia(path) as ledger:
        return sorted(u.use for u in ledger.uses())


def test_discarding_a_reel_frees_its_clips_for_another_day(tmp_path, monkeypatch, capsys):
    path = _ledger(tmp_path, monkeypatch)
    assert _discard(tmp_path, monkeypatch, "day-reel-ireland-2026-11-day9", [1, 2, 3]) == 0
    assert _uses(path) == ["reel:ireland-2026-11/day-8"]
    assert "freed 1 clip frame(s)" in capsys.readouterr().out


def test_a_refused_discard_keeps_the_clips_marked(tmp_path, monkeypatch):
    path = _ledger(tmp_path, monkeypatch)
    assert _discard(tmp_path, monkeypatch, "day-reel-ireland-2026-11-day9", None) != 0
    assert _uses(path) == ["reel:ireland-2026-11/day-8", "reel:ireland-2026-11/day-9"]
