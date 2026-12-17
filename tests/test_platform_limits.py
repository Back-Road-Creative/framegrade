"""Platform length/size limits (publishing/platform_limits.py): refused at enqueue, held on
the queue pass, refused again right before the upload."""

from __future__ import annotations

import hashlib
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from gomoveshift.cli.handlers import dispatch_queue
from gomoveshift.cli.handlers.enqueue_asset import cmd_enqueue_asset
from gomoveshift.publishing import platform_limits, queue_time
from gomoveshift.publishing.asset_plan import build_asset_sidecar, review_hash, write_asset_bundle
from gomoveshift.publishing.day_reels import STANDALONE_RECEIPT_SCHEMA
from gomoveshift.publishing.dispatch import PermanentDeliveryError
from gomoveshift.publishing.enqueue_from_plan import enqueue_from_plan_sidecar
from gomoveshift.publishing.queue import open_queue_db

DURATION = {"seconds": "98.6"}
ALL = ["facebook", "instagram", "youtube"]
OWNER_CHOSE = 'chat message m-1 by owner at 2026-12-07T09:55:00-05:00: "no facebook"'
AT = "2026-12-09T14:00:00+00:00"
NOW = "2026-12-09T13:00:00+00:00"


@pytest.fixture(autouse=True)
def _fake_ffprobe(monkeypatch):
    def _fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd,
            returncode=0,
            stdout=json.dumps(
                {
                    "format": {"duration": DURATION["seconds"]},
                    "streams": [
                        {
                            "codec_type": "video",
                            "codec_name": "h264",
                            "width": 1080,
                            "height": 1920,
                        }
                    ],
                }
            ),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "reel.mp4"
    path.write_bytes(b"reel bytes")
    # A reel carries a measured county place line: its standalone render receipt.
    receipt = {
        "schema": STANDALONE_RECEIPT_SCHEMA,
        "output_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "place_shown": "County Donegal",
    }
    path.with_name(f"{path.stem}.receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    return path


@pytest.fixture
def pushes(monkeypatch):
    sent = []
    deliver = Mock(side_effect=lambda data_dir, bucket, key, send: sent.append(key) or True)
    monkeypatch.setattr(dispatch_queue.notify, "_deliver", deliver)
    return sent


def _config(tmp_path):
    return SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path)))


def _args(video, platforms, **over):
    fields = {
        "video": str(video),
        "platform": list(platforms),
        "at": AT,
        "display_timezone": "UTC",
        "metadata": None,
        "title": "Reel",
        "description": "d",
        "tag": ["ireland"],
        "receipt": None,
        "bundle_dir": None,
        "confirm": None,
        "apply": True,
        "shadow": False,
        "owner_platforms": None,
    }
    fields.update(over)
    return SimpleNamespace(**fields)


def _confirm(video):
    return review_hash("Reel", "d", ["ireland"], hashlib.sha256(video.read_bytes()).hexdigest())


def _rows(tmp_path):
    conn = open_queue_db(tmp_path)
    try:
        return [tuple(r) for r in conn.execute("SELECT platform, status FROM deliveries")]
    finally:
        conn.close()


def _queue_directly(tmp_path, video, platforms):
    """Rows written past the CLI's refusal, as an older route or an earlier release did."""
    doc = build_asset_sidecar(
        video,
        title="Reel",
        description="d",
        tags=["ireland"],
        recording_date="2026-12-09",
        platforms=platforms,
        required_platforms=platforms,
        scheduled_at_utc=AT,
        display_timezone="UTC",
    )
    sidecar, _ = write_asset_bundle(tmp_path / "bundle", doc, None)
    conn = open_queue_db(tmp_path)
    enqueue_from_plan_sidecar(
        conn, sidecar, route=queue_time.HAND, day_public=queue_time.site_day_public
    )
    return conn, doc["shorts"][0]["project_name"]


# --- the table -------------------------------------------------------------------------


def test_every_entry_has_a_source_with_a_url_and_a_read_date():
    assert platform_limits.LIMITS
    for lim in platform_limits.LIMITS.values():
        assert "https://" in lim.source and "read 2026-12-08" in lim.source, lim


def test_the_messages_name_the_limit_and_the_file():
    assert platform_limits.violations("facebook", "reel", duration_s=98.6, size_bytes=1) == [
        "Facebook reels allow 90 s; this is 98.6 s"
    ]
    assert platform_limits.violations(
        "instagram", "reel", duration_s=98.6, size_bytes=1, bitrate_bps=30e6, fps=120
    ) == [
        "Instagram reels allow 25 Mbps; this is 30.0 Mbps",
        "Instagram reels allow 60 fps; this is 120 fps",
    ]
    assert platform_limits.violations("youtube", "short", duration_s=180.0, size_bytes=1) == []
    assert platform_limits.violations("youtube", "short", duration_s=180.5, size_bytes=1)


def test_a_98_second_instagram_reel_passes_and_tiktok_has_no_entry():
    assert platform_limits.violations("instagram", "reel", duration_s=98.6, size_bytes=1) == []
    assert platform_limits.delivery_violations("tiktok", SimpleNamespace()) == []


def test_instagram_size_and_a_too_short_reel_are_refused():
    big = platform_limits.violations("instagram", "reel", duration_s=30, size_bytes=310_000_000)
    assert big == ["Instagram reels allow 300 MB; this is 310.0 MB"]
    short = platform_limits.violations("facebook", "reel", duration_s=2.0, size_bytes=1)
    assert short == ["Facebook reels need at least 3 s; this is 2.0 s"]


# --- queue time ------------------------------------------------------------------------


def test_an_over_limit_reel_with_facebook_chosen_is_refused_with_one_push(
    tmp_path, video, pushes, capsys
):
    rc = cmd_enqueue_asset(_args(video, ALL, confirm=_confirm(video)), _config(tmp_path))

    assert rc == 2
    assert "Facebook reels allow 90 s; this is 98.6 s" in capsys.readouterr().out
    assert _rows(tmp_path) == []
    assert len(pushes) == 1
    # The same refusal again is the same alert: no second push.
    cmd_enqueue_asset(_args(video, ALL, confirm=_confirm(video)), _config(tmp_path))
    assert len(pushes) == 1


def test_a_dry_run_refuses_too_but_pushes_nothing(tmp_path, video, pushes, capsys):
    rc = cmd_enqueue_asset(_args(video, ALL, apply=False), _config(tmp_path))

    assert rc == 2
    assert "Facebook reels allow 90 s" in capsys.readouterr().out
    assert pushes == []


def test_with_facebook_dropped_the_same_file_queues(tmp_path, video, pushes):
    rc = cmd_enqueue_asset(
        _args(
            video,
            ["instagram", "youtube"],
            confirm=_confirm(video),
            owner_platforms=OWNER_CHOSE,
            bundle_dir=str(tmp_path / "bundle"),
        ),
        _config(tmp_path),
    )

    assert rc == 0
    assert {p for p, _ in _rows(tmp_path)} == {"instagram", "youtube"}
    assert pushes == []


def test_every_violation_is_listed(tmp_path, video, pushes, capsys):
    DURATION["seconds"] = "200.0"
    try:
        rc = cmd_enqueue_asset(_args(video, ALL, confirm=_confirm(video)), _config(tmp_path))
    finally:
        DURATION["seconds"] = "98.6"
    out = capsys.readouterr().out
    assert rc == 2
    assert "Facebook reels allow 90 s; this is 200.0 s" in out
    assert "YouTube Shorts allow 180 s; this is 200.0 s" in out


def test_a_day_reel_over_a_chosen_platforms_limit_is_refused_whole():
    from gomoveshift.publishing import day_reels

    media = SimpleNamespace(width=1080, height=1920, duration_seconds=98.6, size_bytes=1)
    request = SimpleNamespace(platforms=("facebook", "instagram", "youtube"))
    platforms, refusal = day_reels._short_platforms(request, media)
    assert platforms == ()
    assert refusal == "not queued: Facebook reels allow 90 s; this is 98.6 s"
    kept, none = day_reels._short_platforms(SimpleNamespace(platforms=("instagram",)), media)
    assert (kept, none) == (("instagram",), "")


def test_the_short_ceiling_is_still_180_seconds():
    from gomoveshift.publishing import day_reels

    assert day_reels.MAX_SHORT_SECONDS == 180.0


# --- the queue pass and the upload -------------------------------------------------------


def test_a_queued_over_limit_row_is_held_with_one_push_and_no_second(tmp_path, video, pushes):
    conn, _ = _queue_directly(tmp_path, video, ["facebook", "instagram"])
    loader = dispatch_queue.SidecarRecordLoader(tmp_path, conn=conn)
    try:
        first = platform_limits.hold_over_limit_rows(conn, loader, NOW)
        assert dispatch_queue.push_queue_alerts(conn) == 1
        again = platform_limits.hold_over_limit_rows(conn, loader, "2026-12-09T14:00:00+00:00")
        assert dispatch_queue.push_queue_alerts(conn) == 0
        status = dict(conn.execute("SELECT platform, status FROM deliveries").fetchall())
    finally:
        conn.close()

    assert len(first) == 1 and "Facebook reels allow 90 s; this is 98.6 s" in first[0]
    assert again == []
    assert status == {"facebook": "needs_operator", "instagram": "queued"}
    assert len(pushes) == 1


def test_the_upload_check_refuses_the_same_file(tmp_path, video):
    conn, project = _queue_directly(tmp_path, video, ["facebook", "instagram"])
    loader = dispatch_queue.SidecarRecordLoader(tmp_path, conn=conn)
    inner = Mock()
    handlers = dispatch_queue.guard_platform_limits(
        {"facebook": inner, "instagram": inner, "tiktok": inner}, loader
    )
    row = {"project_name": project, "short_index": 0}
    try:
        with pytest.raises(PermanentDeliveryError, match="Facebook reels allow 90 s"):
            handlers["facebook"](row)
        assert inner.call_count == 0
        handlers["instagram"](row)  # 98.6 s fits an Instagram reel
        handlers["tiktok"](row)  # not in the table: untouched
    finally:
        conn.close()
    assert inner.call_count == 2
