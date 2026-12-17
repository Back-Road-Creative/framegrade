"""``enqueue-asset --owner-platforms``: a reel the owner sent to fewer than all three
platforms in a chat (cli/handlers/enqueue_asset.py, asset_plan.build_asset_sidecar)."""

from __future__ import annotations

import hashlib
import json
import subprocess
from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers.enqueue_asset import cmd_enqueue_asset
from gomoveshift.publishing.day_reels import STANDALONE_RECEIPT_SCHEMA
from gomoveshift.publishing.queue import open_queue_db

OWNER_CHOSE = 'chat message m-1 by owner at 2026-12-07T09:55:00-05:00: "1 short only"'


@pytest.fixture(autouse=True)
def _vertical_ffprobe(monkeypatch):
    def _fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd,
            returncode=0,
            stdout=json.dumps(
                {
                    "format": {"duration": "30.0"},
                    "streams": [
                        {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}
                    ],
                }
            ),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)


@pytest.fixture
def reel(tmp_path):
    path = tmp_path / "reel.mp4"
    path.write_bytes(b"day reel bytes")
    # Every reel carries a measured county place line (asset_reel_place): this one has
    # its standalone render receipt beside it.
    receipt = {
        "schema": STANDALONE_RECEIPT_SCHEMA,
        "output_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "place_shown": "County Donegal",
    }
    path.with_name(f"{path.stem}.receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    return path


def _args(video, **over):
    fields = {
        "video": str(video),
        "platform": ["youtube"],
        "at": "2026-12-07T21:00:00+00:00",
        "display_timezone": "America/New_York",
        "metadata": None,
        "title": "Assaranca Waterfall",
        "description": "An overcast day.",
        "tag": ["ireland"],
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


def _rows(tmp_path):
    conn = open_queue_db(tmp_path)
    try:
        return [r["platform"] for r in conn.execute("SELECT platform FROM deliveries")]
    finally:
        conn.close()


def test_a_reel_to_youtube_alone_is_still_refused_without_the_owners_choice(tmp_path, reel, capsys):
    rc = cmd_enqueue_asset(_args(reel), _config(tmp_path))

    assert rc == 1
    assert "leaves out ['facebook', 'instagram']" in capsys.readouterr().out


def test_the_owners_chat_choice_lets_a_reel_go_to_youtube_alone(tmp_path, reel, capsys):
    rc = cmd_enqueue_asset(_args(reel, owner_platforms=OWNER_CHOSE), _config(tmp_path))

    out = capsys.readouterr().out
    assert rc == 0, out
    assert "platforms: youtube, chosen by the owner" in out
    assert OWNER_CHOSE in out
    assert "facebook:" not in out and "instagram:" not in out


def test_applied_it_queues_only_the_youtube_row(tmp_path, reel, capsys):
    cmd_enqueue_asset(_args(reel, owner_platforms=OWNER_CHOSE), _config(tmp_path))
    review = [
        line.split(": ", 1)[1]
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("review hash: ")
    ][0]

    rc = cmd_enqueue_asset(
        _args(
            reel,
            owner_platforms=OWNER_CHOSE,
            apply=True,
            confirm=review,
            bundle_dir=str(tmp_path / "bundle"),
        ),
        _config(tmp_path),
    )

    assert rc == 0, capsys.readouterr().out
    assert _rows(tmp_path) == ["youtube"]


def test_free_text_is_not_the_owners_choice_and_nothing_is_written(tmp_path, reel, capsys):
    rc = cmd_enqueue_asset(
        _args(reel, owner_platforms="JP said youtube only", bundle_dir=str(tmp_path / "b")),
        _config(tmp_path),
    )

    assert rc == 1
    assert "a chat approval must read exactly" in capsys.readouterr().out
    assert not (tmp_path / "b").exists()
