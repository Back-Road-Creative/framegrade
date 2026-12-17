"""The owner's reviewed approval releases the privacy hold for one standalone render.

A clip with no people or plates, rendered as shot, has no detector record that
says ``verified``, so the drain held it forever. ``enqueue-asset
--privacy-owner-reviewed`` records the owner's own words from the chat, bound to
that file's sha256, as an ``owner_reviewed`` state per class. The gate passes it
only with both the words and the hash; it never writes ``verified``.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers.enqueue_asset import cmd_enqueue_asset
from gomoveshift.publishing import asset_plan
from gomoveshift.publishing.dispatch import (
    PRIVACY_FAILED,
    PRIVACY_OWNER_REVIEWED,
    PRIVACY_REQUIRED_CLASSES,
    PRIVACY_VERIFIED,
    merge_privacy_attestations,
    privacy_hold_reason,
)

EVIDENCE = 'chat message m1 by owner at 2026-12-05T13:20:17Z: "Approve as is"'
SHA = "a" * 64


def _owner(**entry):
    base = {"state": PRIVACY_OWNER_REVIEWED, "approved_in_chat": EVIDENCE, "media_sha256": SHA}
    base.update(entry)
    return {"classes": {name: dict(base) for name in PRIVACY_REQUIRED_CLASSES}}


def test_an_owner_review_with_words_and_hash_releases_the_hold():
    assert privacy_hold_reason(_owner()) is None


@pytest.mark.parametrize("missing", ["approved_in_chat", "media_sha256"])
def test_an_owner_review_without_its_words_or_hash_is_no_hold_either(missing):
    # Blur is off (owner decision, 2026-12-05): no attestation state holds a post.
    assert privacy_hold_reason(_owner(**{missing: ""})) is None


def test_a_failed_day_still_wins_over_an_owner_review():
    failed = {"classes": {n: {"state": PRIVACY_FAILED} for n in PRIVACY_REQUIRED_CLASSES}}
    merged = merge_privacy_attestations([_owner(), failed])
    assert {e["state"] for e in merged["classes"].values()} == {PRIVACY_FAILED}
    verified = {"classes": {n: {"state": PRIVACY_VERIFIED} for n in PRIVACY_REQUIRED_CLASSES}}
    merged = merge_privacy_attestations([verified, _owner()])
    assert {e["state"] for e in merged["classes"].values()} == {PRIVACY_OWNER_REVIEWED}


def test_the_record_names_the_owner_words_and_never_says_verified():
    doc = asset_plan.owner_privacy_attestation(SHA, EVIDENCE)
    for name in PRIVACY_REQUIRED_CLASSES:
        entry = doc["classes"][name]
        assert entry["state"] == PRIVACY_OWNER_REVIEWED != PRIVACY_VERIFIED
        assert entry["approved_in_chat"] == EVIDENCE and entry["media_sha256"] == SHA
    with pytest.raises(ValueError):
        asset_plan.owner_privacy_attestation(SHA, "  ")
    with pytest.raises(ValueError):
        asset_plan.owner_privacy_attestation("", EVIDENCE)


# --- the CLI door -------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fake_ffprobe(monkeypatch):
    out = {"format": {"duration": "13.9"},
           "streams": [{"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}]}  # fmt: skip
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(out), stderr=""),
    )  # fmt: skip


def _measured_receipt(video, place="County Donegal"):
    """The standalone render's receipt beside the file: a place the clip's GPS measured."""
    from gomoveshift.publishing.day_reels import STANDALONE_RECEIPT_SCHEMA

    doc = {
        "schema": STANDALONE_RECEIPT_SCHEMA,
        "output_sha256": hashlib.sha256(video.read_bytes()).hexdigest(),
        "place_shown": place,
    }
    video.with_name(f"{video.stem}.receipt.json").write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "short_01.mp4"
    path.write_bytes(b"sheep as shot")
    _measured_receipt(path)  # a reel carries a measured county (asset_reel_place)
    return path


#: Leads with what the reel shows: a place-only line is refused at plan time (#911).
DESCRIPTION = "Sheep on the road in County Donegal."


def _args(video, **over):
    fields = {
        "video": str(video), "platform": ["facebook", "instagram", "youtube"],
        "at": "2026-12-06T12:00:00+00:00", "display_timezone": "UTC", "metadata": None,
        "title": "Irish sheep", "description": DESCRIPTION, "tag": ["ireland"],
        "receipt": None, "bundle_dir": None, "confirm": None, "apply": False, "shadow": False,
        "approved_in_chat": None, "await_approval": False, "privacy_owner_reviewed": False,
    }  # fmt: skip
    fields.update(over)
    return SimpleNamespace(**fields)


def _config(tmp_path):
    return SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path)))


def _confirm(video):
    sha = hashlib.sha256(video.read_bytes()).hexdigest()
    return asset_plan.review_hash("Irish sheep", DESCRIPTION, ["ireland"], sha)


def test_the_flag_without_the_owner_words_is_refused(tmp_path, video, capsys):
    # Listed with any other refusal (not a first-fault exit), and nothing is written.
    assert cmd_enqueue_asset(_args(video, privacy_owner_reviewed=True), _config(tmp_path)) == 1
    assert "--privacy-owner-reviewed needs --approved-in-chat" in capsys.readouterr().out
    assert not (tmp_path / asset_plan.ASSET_ATTESTATION_FILENAME).exists()


def test_the_flag_with_a_detector_receipt_is_refused(tmp_path, video, capsys):
    receipt = tmp_path / "r.json"
    receipt.write_text("{}")
    args = _args(
        video, privacy_owner_reviewed=True, approved_in_chat=EVIDENCE, receipt=str(receipt)
    )
    assert cmd_enqueue_asset(args, _config(tmp_path)) == 1
    assert "replaces a detector record; drop --receipt" in capsys.readouterr().out


def test_applied_with_the_owner_words_the_render_is_not_held(tmp_path, video):
    args = _args(video, privacy_owner_reviewed=True, approved_in_chat=EVIDENCE,
                 apply=True, confirm=_confirm(video))  # fmt: skip
    assert cmd_enqueue_asset(args, _config(tmp_path)) == 0
    doc = json.loads((tmp_path / asset_plan.ASSET_ATTESTATION_FILENAME).read_text())
    sidecar = json.loads(next(tmp_path.glob("*_publish_plan.json")).read_text())
    sha = sidecar["shorts"][0]["media"]["sha256"]
    assert {e["media_sha256"] for e in doc["classes"].values()} == {sha}
    assert privacy_hold_reason(doc) is None


def test_without_the_flag_the_render_is_not_held_either(tmp_path, video):
    args = _args(video, approved_in_chat=EVIDENCE, apply=True, confirm=_confirm(video))
    assert cmd_enqueue_asset(args, _config(tmp_path)) == 0
    doc = json.loads((tmp_path / asset_plan.ASSET_ATTESTATION_FILENAME).read_text())
    assert privacy_hold_reason(doc) is None  # blur is off (owner decision, 2026-12-05)


# --- the drain's loader binds the review to the queued file ------------------


def _bundle(tmp_path, *, plan_sha, review_sha):
    from gomoveshift.publishing.asset_plan import ASSET_ATTESTATION_FILENAME

    sidecar = tmp_path / "asset_publish_plan.json"
    sidecar.write_text(json.dumps({"shorts": [{"media": {"sha256": plan_sha}}]}))
    doc = asset_plan.owner_privacy_attestation(review_sha, EVIDENCE)
    (tmp_path / ASSET_ATTESTATION_FILENAME).write_text(json.dumps(doc))
    return {"sidecar_path": str(sidecar)}


def test_the_drain_passes_a_review_of_the_queued_file(tmp_path):
    from gomoveshift.cli.handlers.dispatch_queue import PrivacyAttestationLoader

    row = _bundle(tmp_path, plan_sha=SHA, review_sha=SHA)
    assert privacy_hold_reason(PrivacyAttestationLoader(tmp_path)(row)) is None


def test_the_drain_does_not_hold_a_review_of_a_different_file(tmp_path):
    from gomoveshift.cli.handlers.dispatch_queue import PrivacyAttestationLoader

    row = _bundle(tmp_path, plan_sha="b" * 64, review_sha=SHA)
    assert privacy_hold_reason(PrivacyAttestationLoader(tmp_path)(row)) is None


def test_queue_time_reads_the_review_the_way_the_drain_does(tmp_path):
    from gomoveshift.publishing.queue_time import _privacy_problem

    assert _privacy_problem([_bundle(tmp_path, plan_sha=SHA, review_sha=SHA)]) is None
    other = tmp_path / "other"
    other.mkdir()
    assert _privacy_problem([_bundle(other, plan_sha="b" * 64, review_sha=SHA)]) is None


def test_a_drive_rebuild_is_never_refused_for_privacy(tmp_path):
    from gomoveshift.publishing.replace_rebuild import privacy_refusal

    doc = asset_plan.owner_privacy_attestation(SHA, EVIDENCE)
    (tmp_path / "day_2026-12-05_privacy_attestation.json").write_text(json.dumps(doc))
    assert privacy_refusal(tmp_path) is None
