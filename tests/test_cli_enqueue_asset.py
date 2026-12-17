"""``gomoveshift enqueue-asset`` (cli/handlers/enqueue_asset.py)."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers.enqueue_asset import cmd_enqueue_asset
from gomoveshift.publishing.asset_plan import review_hash
from gomoveshift.publishing.queue import open_queue_db


@pytest.fixture(autouse=True)
def _fake_ffprobe(monkeypatch):
    def _fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd,
            returncode=0,
            stdout=json.dumps(
                {
                    "format": {"duration": "9.0"},
                    "streams": [
                        {
                            "codec_type": "video",
                            "codec_name": "h264",
                            "width": 1920,
                            "height": 1080,
                        }
                    ],
                }
            ),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "route.mp4"
    path.write_bytes(b"route story bytes")
    return path


def _config(tmp_path):
    return SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path)))


def _args(video, **over):
    fields = {
        "video": str(video),
        "platform": ["youtube"],
        "at": "2026-09-05T14:00:00+00:00",
        "display_timezone": "UTC",
        "metadata": None,
        "title": "A Drive Through the Hills",
        "description": "Scenic loop.",
        "tag": ["ireland"],
        "receipt": None,
        "bundle_dir": None,
        "confirm": None,
        "apply": False,
        "shadow": False,
    }
    fields.update(over)
    return SimpleNamespace(**fields)


def _sha256_of(video) -> str:
    import hashlib

    return hashlib.sha256(video.read_bytes()).hexdigest()


def test_dry_run_prints_hash_and_writes_nothing(tmp_path, video, capsys):
    rc = cmd_enqueue_asset(_args(video), _config(tmp_path))

    assert rc == 0
    out = capsys.readouterr().out
    assert "review hash:" in out
    assert "DRY RUN" in out
    assert list(video.parent.glob("*_publish_plan.json")) == []
    assert list(video.parent.glob("day_*_privacy_attestation.json")) == []


def test_apply_without_matching_confirm_refuses(tmp_path, video):
    rc = cmd_enqueue_asset(_args(video, apply=True, confirm="not-the-hash"), _config(tmp_path))

    assert rc == 2
    assert list(video.parent.glob("*_publish_plan.json")) == []


def test_apply_with_matching_confirm_spools_one_row_per_platform(tmp_path, video):
    expected_hash = review_hash(
        "A Drive Through the Hills", "Scenic loop.", ["ireland"], _sha256_of(video)
    )

    rc = cmd_enqueue_asset(
        _args(
            video,
            platform=["youtube", "facebook"],
            apply=True,
            confirm=expected_hash,
            bundle_dir=str(tmp_path / "bundle"),
        ),
        _config(tmp_path),
    )

    assert rc == 0
    conn = open_queue_db(tmp_path)
    try:
        rows = conn.execute("SELECT platform FROM deliveries ORDER BY platform").fetchall()
    finally:
        conn.close()
    assert sorted(r["platform"] for r in rows) == ["facebook", "youtube"]


def test_apply_with_no_receipt_spools_and_records_an_inconclusive_attestation(tmp_path, video):
    from gomoveshift.publishing import dispatch
    from gomoveshift.publishing.asset_plan import ASSET_ATTESTATION_FILENAME

    expected_hash = review_hash(
        "A Drive Through the Hills", "Scenic loop.", ["ireland"], _sha256_of(video)
    )
    bundle_dir = tmp_path / "bundle"

    rc = cmd_enqueue_asset(
        _args(video, apply=True, confirm=expected_hash, bundle_dir=str(bundle_dir)),
        _config(tmp_path),
    )

    assert rc == 0
    attestation = json.loads((bundle_dir / ASSET_ATTESTATION_FILENAME).read_text())
    merged = dispatch.merge_privacy_attestations([attestation])
    assert dispatch.privacy_hold_reason(merged) is None  # blur off (owner, 2026-12-05)


def test_apply_refused_as_duplicate_content_prints_reason_and_exits_nonzero(
    tmp_path, video, capsys
):
    """A plan refused as duplicate content wrote no row; it must say so, not print
    ``enqueued=0`` and exit 0 as if nothing was asked."""
    first = tmp_path / "first"
    first.mkdir()
    second = tmp_path / "second"
    second.mkdir()
    other = second / "other.mp4"
    other.write_bytes(b"different bytes, same title")

    def _apply(path, bundle):
        digest = review_hash(
            "A Drive Through the Hills", "Scenic loop.", ["ireland"], _sha256_of(path)
        )
        return cmd_enqueue_asset(
            _args(path, apply=True, confirm=digest, bundle_dir=str(bundle)),
            _config(tmp_path),
        )

    assert _apply(video, first) == 0
    capsys.readouterr()

    rc = _apply(other, second / "bundle")
    out = capsys.readouterr().out

    assert rc == 3
    assert "enqueued=0" in out
    assert "refused:" in out
    assert "duplicate_content:youtube title matches delivery" in out


def test_caption_flags_set_each_platforms_text_and_are_covered_by_confirm(tmp_path, video):
    from gomoveshift.cli.handlers.enqueue_asset import confirm_hash

    reel = "Sheep of Donegal checking me out\n\nFull story at the link in our bio."
    plain = "Sheep of Donegal checking me out"
    record_hash = review_hash(
        "A Drive Through the Hills", "Scenic loop.", ["ireland"], _sha256_of(video)
    )
    expected = confirm_hash(record_hash, reel, plain)
    assert expected != record_hash  # the captions are part of what is confirmed
    assert confirm_hash(record_hash, None, None) == record_hash  # unchanged without them

    over = dict(caption=reel, facebook_caption=plain, platform=["facebook", "instagram"])
    stale = confirm_hash(record_hash, reel + "!", plain)
    rc = cmd_enqueue_asset(_args(video, apply=True, confirm=stale, **over), _config(tmp_path))
    assert rc == 2  # a caption changed after review is refused

    bundle = tmp_path / "bundle"
    rc = cmd_enqueue_asset(
        _args(video, apply=True, confirm=expected, bundle_dir=str(bundle), **over),
        _config(tmp_path),
    )
    assert rc == 0
    [sidecar] = bundle.glob("*_publish_plan.json")
    record = json.loads(sidecar.read_text())["shorts"][0]
    assert record["payloads"]["instagram"] == {"caption": reel}
    assert record["payloads"]["facebook"] == {"description": plain}
    assert record["reviewed_plan_hash"] == record_hash  # the record's own hash is unchanged


def test_relative_bundle_dir_is_stored_as_an_absolute_sidecar_path(tmp_path, video, monkeypatch):
    # 2026-12-08: `--bundle-dir reel-fb90` stored the relative path; the drain runs from the
    # service directory, could not read the plan, and held the Facebook reel at its slot.
    from pathlib import Path

    expected_hash = review_hash(
        "A Drive Through the Hills", "Scenic loop.", ["ireland"], _sha256_of(video)
    )
    monkeypatch.chdir(tmp_path)

    rc = cmd_enqueue_asset(
        _args(video, apply=True, confirm=expected_hash, bundle_dir="bundle"),
        _config(tmp_path),
    )

    assert rc == 0
    conn = open_queue_db(tmp_path)
    try:
        (stored,) = conn.execute("SELECT sidecar_path FROM deliveries").fetchone()
    finally:
        conn.close()
    assert Path(stored).is_absolute()
    assert Path(stored).parent == (tmp_path / "bundle").resolve()
