"""An asset going out as a reel must carry a measured county place line and the site text.

``queue enqueue-asset`` has no render of its own, so the drive's record of the exact file is
the proof (``asset_reel_place``). No measured county, no reel; no override.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from gomoveshift.pipeline.ffmpeg_filters import WEBSITE_TEXT
from gomoveshift.publishing.asset_plan import build_asset_sidecar

REEL = ("facebook", "instagram", "youtube")


@pytest.fixture(autouse=True)
def _vertical_probe(monkeypatch):
    def _fake_run(cmd, **kwargs):
        doc = {
            "format": {"duration": "12.5"},
            "streams": [
                {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}
            ],
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(doc), stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)


def _drive(tmp_path, *, regions=("County Cork",), source="clip_gps", ost="Clonakilty", audit=True):
    """A drive project with one Short, its publish plan entry and its shorts audit."""
    project = tmp_path / "ireland-2025-09-17-baltimore"
    lf_dir = project / "shorts" / "lf_01"
    lf_dir.mkdir(parents=True)
    short = lf_dir / "short_06.mp4"
    short.write_bytes(b"drive short bytes")
    plan = {
        "shorts": [
            {
                "media": {"path": str(short)},
                "lf_index": 1,
                "recording_date": "2025-09-17",
                "sampled_regions": list(regions),
            }
        ]
    }
    (project / f"{project.name}_publish_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    if audit:
        stages = project / "_stages"
        stages.mkdir()
        row = {
            "rank": 6,
            "parent_lf_index": 1,
            "ost_text": ost,
            "regions": list(regions),
            "place_source": source,
        }
        (stages / "shorts_ost_audit_2025-09-17.json").write_text(
            json.dumps({"shorts": [row]}), encoding="utf-8"
        )
    return short


def _build(video, **over):
    kwargs = dict(
        title="Driving through County Cork",
        description="A drive.",
        tags=("ireland",),
        recording_date="2025-09-17",
        platforms=REEL,
        scheduled_at_utc="2026-12-08T14:00:00+00:00",
    )
    kwargs.update(over)
    return build_asset_sidecar(video, **kwargs)


def test_a_drive_short_with_a_measured_county_and_site_text_passes(tmp_path):
    record = _build(_drive(tmp_path))["shorts"][0]
    assert record["sampled_regions"] == ["County Cork"]


def test_an_empty_sampled_regions_is_refused_naming_the_file(tmp_path):
    short = _drive(tmp_path, regions=())
    with pytest.raises(ValueError, match=r"short_06\.mp4.*no measured county"):
        _build(short)


def test_a_placeless_record_is_refused(tmp_path):
    short = _drive(tmp_path, source="placeless_label", ost="Through The Quiet Hills")
    with pytest.raises(ValueError, match=r"no measured county.*placeless_label"):
        _build(short)


def test_a_drive_short_with_no_audit_of_its_burned_text_is_refused(tmp_path):
    with pytest.raises(ValueError, match=r"shorts_ost_audit_2025-09-17\.json"):
        _build(_drive(tmp_path, audit=False))


def test_a_short_too_short_to_carry_the_site_text_is_refused(tmp_path, monkeypatch):
    short = _drive(tmp_path)

    def _fake_run(cmd, **kwargs):
        doc = {
            "format": {"duration": "4.0"},
            "streams": [
                {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}
            ],
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(doc), stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    with pytest.raises(ValueError, match=WEBSITE_TEXT):
        _build(short)


def test_a_non_drive_file_with_no_record_is_refused(tmp_path):
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"a reel with no drive")
    with pytest.raises(ValueError, match=r"reel\.mp4 has no record.*no drive publish plan"):
        _build(video)


def _receipt(video, **over):
    import hashlib

    from gomoveshift.publishing.day_reels import STANDALONE_RECEIPT_SCHEMA

    doc = {
        "schema": STANDALONE_RECEIPT_SCHEMA,
        "output_sha256": hashlib.sha256(video.read_bytes()).hexdigest(),
        "place_shown": "County Kerry",
    }
    doc.update(over)
    video.with_name(f"{video.stem}.receipt.json").write_text(json.dumps(doc), encoding="utf-8")


def test_a_standalone_reel_with_its_receipt_place_passes(tmp_path):
    video = tmp_path / "short_01.mp4"
    video.write_bytes(b"standalone reel")
    _receipt(video)
    assert _build(video)["shorts"][0]["media"]["path"] == str(video)


def test_a_standalone_reel_whose_receipt_shows_no_place_is_refused(tmp_path):
    video = tmp_path / "short_01.mp4"
    video.write_bytes(b"standalone reel")
    _receipt(video, place_shown="")
    with pytest.raises(ValueError, match=r"short_01\.mp4.*no measured county"):
        _build(video)


def test_a_receipt_of_another_render_is_not_borrowed(tmp_path):
    video = tmp_path / "short_01.mp4"
    video.write_bytes(b"standalone reel")
    _receipt(video, output_sha256="0" * 64)
    with pytest.raises(ValueError, match="has no record"):
        _build(video)


def test_a_landscape_film_is_not_a_reel_and_is_not_gated(tmp_path, monkeypatch):
    def _fake_run(cmd, **kwargs):
        doc = {
            "format": {"duration": "600"},
            "streams": [
                {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080}
            ],
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(doc), stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    video = tmp_path / "film.mp4"
    video.write_bytes(b"film")
    assert _build(video, platforms=("youtube",))["shorts"][0]["sampled_regions"] == []


def test_the_refusal_happens_before_anything_is_written_or_queued(tmp_path):
    """build raises before any bundle file, so the queue DB is never opened."""
    short = _drive(tmp_path, regions=())
    before = sorted(p.name for p in tmp_path.rglob("*"))
    with pytest.raises(ValueError):
        _build(short)
    assert sorted(p.name for p in tmp_path.rglob("*")) == before


def test_the_enqueue_handler_refuses_a_reel_with_no_county_and_queues_nothing(tmp_path, capsys):
    from types import SimpleNamespace

    from gomoveshift.cli.handlers.enqueue_asset import cmd_enqueue_asset

    short = _drive(tmp_path, regions=())
    args = SimpleNamespace(
        video=str(short), platform=list(REEL), at="2026-12-08T14:00:00+00:00",
        display_timezone="UTC", metadata=None, title="T", description="D", tag=["x"],
        receipt=None, bundle_dir=None, confirm="x", apply=True, shadow=False,
    )  # fmt: skip
    config = SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path / "queue")))
    rc = cmd_enqueue_asset(args, config)
    out = capsys.readouterr().out
    # Every refusal is listed at once; the stand-in --confirm is refused too (exit 2).
    assert rc == 2
    assert "no measured county" in out
    assert "content changed since review" in out
    assert not (tmp_path / "queue").exists()  # the queue DB was never opened
    assert not list(short.parent.glob("*_publish_plan.json"))
