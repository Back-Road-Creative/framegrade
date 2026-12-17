"""``enqueue-asset`` pushes its refusals and picks the next slot without ``--at``."""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from gomoveshift.cli.handlers import enqueue_asset as handler
from gomoveshift.publishing import day_reel_request_alerts, day_reel_schedule
from gomoveshift.publishing.day_reels import STANDALONE_RECEIPT_SCHEMA
from gomoveshift.publishing.queue import open_queue_db

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def _cadence():
    region = SimpleNamespace(
        shorts_times=[datetime(2000, 1, 1, 9).time(), datetime(2000, 1, 1, 17).time()]
    )
    return SimpleNamespace(regions={"r": region}, tz=ZoneInfo("UTC"))


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    def _fake_run(cmd, **kwargs):
        out = {
            "format": {"duration": "30.0"},
            "streams": [
                {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}
            ],
        }
        return subprocess.CompletedProcess(cmd, returncode=0, stdout=json.dumps(out), stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    monkeypatch.setattr(handler, "_now", lambda: NOW)
    monkeypatch.setattr(day_reel_schedule, "default_cadence", _cadence)
    sent = []
    monkeypatch.setattr(
        day_reel_request_alerts,
        "notify_sender",
        lambda data_dir=None: lambda alert, text: sent.append(text) or True,
    )
    return sent


@pytest.fixture
def sent(_env):
    return _env


def _make_reel(tmp_path, receipt=True):
    path = tmp_path / "reel.mp4"
    path.write_bytes(b"day reel bytes")
    if receipt:
        doc = {
            "schema": STANDALONE_RECEIPT_SCHEMA,
            "output_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "place_shown": "County Donegal",
        }
        path.with_name("reel.receipt.json").write_text(json.dumps(doc), encoding="utf-8")
    return path


def _args(video, **over):
    fields = {
        "video": str(video),
        "platform": ["facebook", "instagram", "youtube"],
        "at": None,
        "display_timezone": "UTC",
        "metadata": None,
        "title": "Assaranca Waterfall",
        "description": "An overcast day.",
        "tag": [],
        "receipt": None,
        "bundle_dir": None,
        "confirm": None,
        "apply": False,
        "shadow": False,
        "owner_platforms": None,
    }
    fields.update(over)
    return SimpleNamespace(**fields)


def _config(tmp_path):
    return SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path)))


def test_a_refused_enqueue_pushes_once_with_the_refusal_text(tmp_path, capsys, sent):
    video = _make_reel(tmp_path, receipt=False)

    rc = handler.cmd_enqueue_asset(_args(video, at="2026-12-08T09:00:00+00:00"), _config(tmp_path))

    out = capsys.readouterr().out
    assert rc == 1
    refusal = out.split("Error: ", 1)[1].splitlines()[0]
    assert len(sent) == 1
    assert refusal in sent[0]
    assert "reel.mp4" in sent[0]


def test_a_clean_dry_run_pushes_nothing(tmp_path, sent):
    rc = handler.cmd_enqueue_asset(
        _args(_make_reel(tmp_path), at="2026-12-08T09:00:00+00:00"), _config(tmp_path)
    )
    assert rc == 0
    assert sent == []


def test_omitting_at_picks_the_scheduler_slot_and_names_it(tmp_path, capsys, sent):
    conn = open_queue_db(tmp_path)
    conn.close()
    expected = day_reel_schedule.reel_slot(NOW, NOW, _cadence(), None, set()).isoformat()

    rc = handler.cmd_enqueue_asset(_args(_make_reel(tmp_path)), _config(tmp_path))

    out = capsys.readouterr().out
    assert rc == 0, out
    assert expected == "2026-12-07T17:00:00+00:00"
    assert f"slot: {expected}" in out


def test_the_chosen_slot_is_part_of_the_review_hash(tmp_path, capsys, sent):
    video = _make_reel(tmp_path)
    handler.cmd_enqueue_asset(_args(video), _config(tmp_path))
    auto = capsys.readouterr().out.split("review hash: ")[1].split()[0]
    handler.cmd_enqueue_asset(_args(video, at="2026-12-07T17:00:00+00:00"), _config(tmp_path))
    explicit = capsys.readouterr().out.split("review hash: ")[1].split()[0]
    assert auto != explicit
