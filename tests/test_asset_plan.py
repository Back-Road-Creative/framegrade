"""Standalone-asset enqueue bundle (``publishing/asset_plan.py``).

``subprocess.run`` is faked to return a valid ffprobe probe (matching
``tests/test_media_fingerprint.py``) so no real ffmpeg is required.
"""

from __future__ import annotations

import hashlib
import json
import subprocess

import pytest

from gomoveshift.publishing import dispatch
from gomoveshift.publishing.asset_plan import (
    ASSET_ATTESTATION_FILENAME,
    build_asset_sidecar,
    drive_short_regions,
    review_hash,
    write_asset_bundle,
)
from gomoveshift.cli.handlers.dispatch_queue import PrivacyAttestationLoader
from gomoveshift.publishing.plan_io import load_publish_plan


@pytest.fixture(autouse=True)
def _fake_ffprobe(monkeypatch):
    def _fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd,
            returncode=0,
            stdout=json.dumps(
                {
                    "format": {"duration": "12.5"},
                    "streams": [
                        {
                            "codec_type": "video",
                            "codec_name": "h264",
                            "width": probe["width"],
                            "height": probe["height"],
                        }
                    ],
                }
            ),
            stderr="",
        )

    # A route-story film is landscape; a test that needs a reel sets it vertical.
    probe = {"width": 1920, "height": 1080}
    monkeypatch.setattr(subprocess, "run", _fake_run)
    return probe


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "route.mp4"
    path.write_bytes(b"route-story film bytes")
    return path


def _build(video, **over):
    kwargs = dict(
        title="Driving the Wicklow Way",
        description="A scenic loop through the mountains.",
        tags=("ireland", "driving"),
        recording_date="2026-09-01",
        platforms=("youtube",),
        scheduled_at_utc="2026-09-05T14:00:00+00:00",
    )
    kwargs.update(over)
    return build_asset_sidecar(video, **kwargs)


def test_sidecar_round_trips_through_load_publish_plan(tmp_path, video):
    doc = _build(video)
    sidecar_path, _ = write_asset_bundle(tmp_path, doc, None)

    plan = load_publish_plan(sidecar_path)

    assert len(plan.shorts) == 1
    record = plan.shorts[0]
    assert record.payloads.youtube.title == "Driving the Wicklow Way"
    assert record.routes.selected == ("youtube",)
    assert record.media.sha256


def test_review_hash_changes_when_title_changes(video):
    doc_a = _build(video, title="Title A")
    doc_b = _build(video, title="Title B")

    assert doc_a["shorts"][0]["reviewed_plan_hash"] != doc_b["shorts"][0]["reviewed_plan_hash"]


def test_review_hash_changes_when_file_changes(tmp_path, video):
    doc_a = _build(video)
    other = tmp_path / "other.mp4"
    other.write_bytes(b"a totally different file")
    doc_b = _build(other)

    assert doc_a["shorts"][0]["reviewed_plan_hash"] != doc_b["shorts"][0]["reviewed_plan_hash"]


def test_review_hash_is_pure_and_deterministic():
    h1 = review_hash("t", "d", ["a", "b"], "sha")
    h2 = review_hash("t", "d", ["a", "b"], "sha")
    assert h1 == h2


def test_missing_attestation_records_every_required_class_inconclusive(tmp_path, video):
    doc = _build(video)
    _, attestation_path = write_asset_bundle(tmp_path, doc, None)

    written = json.loads(attestation_path.read_text(encoding="utf-8"))
    for name in dispatch.PRIVACY_REQUIRED_CLASSES:
        assert written["classes"][name]["state"] == dispatch.PRIVACY_INCONCLUSIVE

    merged = dispatch.merge_privacy_attestations([written])
    assert (
        dispatch.privacy_hold_reason(merged) is None
    )  # blur off (owner, 2026-12-05): recorded, never a hold


def test_receipt_attestation_with_all_verified_clears_the_hold(tmp_path, video):
    doc = _build(video)
    receipt_privacy = {
        "classes": {
            name: {"state": dispatch.PRIVACY_VERIFIED} for name in dispatch.PRIVACY_REQUIRED_CLASSES
        },
        "withheld": [],
    }
    _, attestation_path = write_asset_bundle(tmp_path, doc, receipt_privacy)

    written = json.loads(attestation_path.read_text(encoding="utf-8"))
    merged = dispatch.merge_privacy_attestations([written])
    assert dispatch.privacy_hold_reason(merged) is None
    assert attestation_path.name == ASSET_ATTESTATION_FILENAME


def test_privacy_attestation_loader_reads_the_bundle_dir(tmp_path, video):
    doc = _build(video)
    sidecar_path, _ = write_asset_bundle(tmp_path, doc, None)

    loader = PrivacyAttestationLoader(tmp_path)
    row = {"sidecar_path": str(sidecar_path)}
    attestation = loader(row)

    assert dispatch.privacy_hold_reason(attestation) is None  # blur off (owner, 2026-12-05)


def test_unknown_platform_raises(video):
    with pytest.raises(ValueError, match="unknown platform"):
        _build(video, platforms=("myspace",))


def test_caption_is_the_whole_instagram_and_facebook_text(video):
    caption = "Up on Peakeen Ridge, Sheep's Head. #Ireland"
    record = _build(video, platforms=("instagram", "facebook"), caption=caption)["shorts"][0]
    assert record["payloads"]["instagram"] == {"caption": caption}
    assert record["payloads"]["facebook"] == {"description": caption}


def test_without_caption_instagram_keeps_title_and_description(video):
    record = _build(video, platforms=("instagram",))["shorts"][0]
    assert record["payloads"]["instagram"] == {
        "caption": "Driving the Wicklow Way\n\nA scenic loop through the mountains."
    }


def test_first_comment_is_carried_on_the_record_and_round_trips(tmp_path, video):
    link = "https://gomoveshift.com/journeys/trip/#day-3"
    doc = _build(video, platforms=["youtube", "facebook"], first_comment={"youtube": link})
    assert doc["shorts"][0]["first_comment_by_platform"] == {"youtube": link}
    path, _ = write_asset_bundle(tmp_path, doc, None)
    load_publish_plan(path)


def test_without_first_comment_the_record_names_none(video):
    assert "first_comment_by_platform" not in _build(video)["shorts"][0]


@pytest.mark.parametrize(
    "comment, needle",
    [({"tiktok": "https://gomoveshift.com/"}, "unrouted"), ({"youtube": "  "}, "blank")],
)
def test_first_comment_refuses_an_unrouted_platform_or_blank_text(video, comment, needle):
    with pytest.raises(ValueError, match=needle):
        _build(video, platforms=["youtube"], first_comment=comment)


# --- every reel goes to Facebook, Instagram and YouTube -----------------------


@pytest.mark.parametrize(
    "platforms",
    [
        ("facebook",),
        ("instagram",),
        ("youtube",),
        ("facebook", "instagram"),
        ("facebook", "youtube"),
        ("instagram", "youtube", "tiktok"),
    ],
)
def test_a_reel_queued_to_fewer_than_the_three_is_refused(video, _fake_ffprobe, platforms):
    """Any route that builds a reel's sidecar (day-reels, enqueue-asset) goes
    through here, so no route can queue a reel to fewer than the three."""
    _fake_ffprobe.update(width=1080, height=1920)
    with pytest.raises(ValueError, match="a reel goes to Facebook, Instagram and YouTube"):
        _build(video, platforms=platforms)


@pytest.mark.parametrize("extra", [(), ("tiktok",)])
def test_a_reel_queued_to_all_three_is_accepted(video, _fake_ffprobe, extra):
    _fake_ffprobe.update(width=1080, height=1080)
    from gomoveshift.publishing.day_reels import STANDALONE_RECEIPT_SCHEMA

    # a reel carries a measured county: its standalone render receipt (asset_reel_place)
    receipt = {
        "schema": STANDALONE_RECEIPT_SCHEMA,
        "output_sha256": hashlib.sha256(video.read_bytes()).hexdigest(),
        "place_shown": "County Cork",
    }
    video.with_name(f"{video.stem}.receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    doc = _build(video, platforms=("facebook", "instagram", "youtube") + extra)
    assert set(doc["shorts"][0]["routes"]["selected"]) >= {"facebook", "instagram", "youtube"}


def test_a_landscape_film_may_go_to_youtube_alone(video):
    doc = _build(video, platforms=("youtube",))
    assert doc["shorts"][0]["routes"]["selected"] == ["youtube"]


# ── a reel cut from a drive keeps the county the drive measured ───────────


def _drive_short(tmp_path, *, regions=("County Cork",), plan_kind="publish_preview"):
    """A drive's output dir with one Short and the render's own record of it."""
    project = tmp_path / "ireland-2025-09-17-baltimore"
    lf_dir = project / "shorts" / "lf_01"
    lf_dir.mkdir(parents=True)
    short = lf_dir / "short_06.mp4"
    short.write_bytes(b"drive short bytes")
    other = lf_dir / "short_01.mp4"
    other.write_bytes(b"another short")
    doc = {
        "kind": plan_kind,
        "not_for_publish": True,
        "shorts": [
            {"media": {"path": str(other)}, "sampled_regions": ["County Kerry"]},
            {"media": {"path": str(short)}, "sampled_regions": list(regions)},
        ],
    }
    suffix = "publish_preview" if plan_kind == "publish_preview" else "publish_plan"
    (project / f"{project.name}_{suffix}.json").write_text(json.dumps(doc), encoding="utf-8")
    return short


@pytest.mark.parametrize("plan_kind", ["publish_preview", "publish_plan"])
def test_a_drive_short_keeps_the_county_its_render_measured(tmp_path, plan_kind):
    """2026-12-07: the Baltimore reel was queued as an asset with no county, so the
    upload check could not tell 'County Cork' was measured and held it."""
    short = _drive_short(tmp_path, plan_kind=plan_kind)
    assert drive_short_regions(short) == ("County Cork",)
    record = _build(short)["shorts"][0]
    assert record["sampled_regions"] == ["County Cork"]


def test_a_film_outside_a_drive_has_no_measured_county(video):
    assert drive_short_regions(video) == ()
    assert _build(video)["shorts"][0]["sampled_regions"] == []


def test_a_drive_record_of_another_file_is_not_borrowed(tmp_path):
    short = _drive_short(tmp_path)
    stray = short.parent / "short_09.mp4"
    stray.write_bytes(b"not in the render record")
    assert drive_short_regions(stray) == ()
