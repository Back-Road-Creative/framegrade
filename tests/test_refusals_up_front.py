"""Every refusal up front: ``day-reels render-clip`` and ``enqueue-asset`` run every check
before any work, refuse once with every fault and its fix, and ``--check`` prints the same
list (or ``ready``) and stops. Every network fetch is stubbed."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers import day_reels as day_reels_handler
from gomoveshift.cli.handlers.enqueue_asset import cmd_enqueue_asset
from gomoveshift.cli.parser import _build_parser
from gomoveshift.publishing import day_reels, refusals
from gomoveshift.publishing.asset_plan import review_hash
from gomoveshift.publishing.day_reels import (
    STANDALONE_RECEIPT_SCHEMA,
    PlaceNotFoundError,
    StandaloneRenderError,
    render_standalone_clip,
    standalone_preflight,
)

SOURCE_URL = "https://www.letras.com/flogging-molly/185677/"
QUOTE = "Don't let me die still wondering - Flogging Molly"
FB = ("facebook",)
ALL = ["facebook", "instagram", "youtube"]
AT = "2026-12-09T14:00:00+00:00"


def _no_network(url):
    raise AssertionError(f"fetched {url}: a network call in a test")


def _page(url):
    return b"<html><body><p>Don't let me die still wondering</p></body></html>"


def _no_gps(source, place):
    raise PlaceNotFoundError("the clip has no GPS and no GPX folder is set")


def _placed(source, place):
    return "Co. Donegal", ""


@contextmanager
def _free_lock():
    yield


def _clip(path: Path) -> Path:
    path.write_bytes(b"phone clip")
    return path


def _calls_renderer(calls):
    def render(source, output, mask, **shown):
        calls.append(shown)
        shutil.copyfile(source, output)
        return {}

    return render


# --- render-clip -----------------------------------------------------------------------


def test_three_faults_come_back_in_one_run_and_nothing_renders(tmp_path):
    source, out = _clip(tmp_path / "clip.mp4"), tmp_path / "out"
    renders = []
    kwargs = dict(
        quote=QUOTE,  # no quote source
        platforms=FB,
        place_check=_no_gps,  # no place
        duration_of=lambda p: 120.0,  # over Facebook's 90 s
    )
    found = standalone_preflight(source, out, **kwargs)
    whats = [f.what for f in found.faults]
    assert len(whats) == 3
    assert any("--quote-source" in w for w in whats)
    assert any("Facebook reels allow 90 s" in w for w in whats)
    assert any(w.startswith("no place") for w in whats)
    assert all(f.fix for f in found.faults)

    with pytest.raises(StandaloneRenderError) as raised:
        render_standalone_clip(
            source, out, renderer=_calls_renderer(renders), gpu_lock=_free_lock, **kwargs
        )
    message = str(raised.value)
    assert message.startswith("3 refusals:")
    for what in whats:
        assert what in message
    assert renders == []
    assert not out.exists()  # no work folder, no receipt, nothing


def test_no_faults_is_ready_and_the_render_then_passes_its_own_preflight(tmp_path):
    source, out = _clip(tmp_path / "clip.mp4"), tmp_path / "out"
    kwargs = dict(
        quote=QUOTE,
        quote_source=SOURCE_URL,
        quote_fetch=_page,
        platforms=ALL,
        place_check=_placed,
        duration_of=lambda p: 30.0,
    )
    found = standalone_preflight(source, out, **kwargs)
    assert found.ready and found.faults == []
    assert found.quote_verification["url"] == SOURCE_URL

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=green:s=360x640:d=2",
         "-pix_fmt", "yuv420p", str(source)],
        check=True, capture_output=True,
    )  # fmt: skip
    renders = []
    receipt = render_standalone_clip(
        source, out, renderer=_calls_renderer(renders), gpu_lock=_free_lock,
        privacy_reporter=dict, location_check=lambda p: True,
        picture_steps=lambda s, w: (s, {}), **kwargs,
    )  # fmt: skip
    assert renders and receipt["quote_verification"]["url"] == SOURCE_URL


def test_a_source_verified_for_this_reel_is_reused_never_fetched_again(tmp_path):
    source, out = _clip(tmp_path / "clip.mp4"), tmp_path / "out"
    out.mkdir()
    recorded = {"url": SOURCE_URL, "sha256": "a" * 64, "checked_at": "2026-12-08T10:00:00+00:00"}
    (out / "short_01.receipt.json").write_text(
        json.dumps({"quote": QUOTE, "quote_verification": recorded}), encoding="utf-8"
    )
    found = standalone_preflight(
        source, out, quote=QUOTE, quote_source=SOURCE_URL, quote_fetch=_no_network,
        place_check=_placed,
    )  # fmt: skip
    assert found.ready
    assert found.quote_verification == recorded


def test_a_request_files_verified_source_record_is_reused_not_fetched(tmp_path):
    from tests._quote_helpers import quote_source

    found = standalone_preflight(
        _clip(tmp_path / "clip.mp4"), tmp_path / "out",
        quote="The sea runs on - Test Songwriter", quote_source=quote_source(),
        quote_fetch=_no_network, place_check=_placed,
    )  # fmt: skip
    assert found.ready


def test_a_receipt_for_other_words_does_not_stand_in(tmp_path):
    source, out = _clip(tmp_path / "clip.mp4"), tmp_path / "out"
    out.mkdir()
    (out / "short_01.receipt.json").write_text(
        json.dumps({"quote": "other words", "quote_verification": {"url": SOURCE_URL}}),
        encoding="utf-8",
    )
    fetched = []

    def get(url):
        fetched.append(url)
        return _page(url)

    found = standalone_preflight(
        source, out, quote=QUOTE, quote_source=SOURCE_URL, quote_fetch=get, place_check=_placed
    )  # fmt: skip
    assert found.ready and fetched == [SOURCE_URL]


def test_render_clip_check_prints_every_fault_and_renders_nothing(tmp_path, monkeypatch, capsys):
    source, out = _clip(tmp_path / "clip.mp4"), tmp_path / "out"
    monkeypatch.setattr(day_reels, "checked_place", _no_gps)
    monkeypatch.setattr(day_reels, "_clip_seconds", lambda p: 120.0)

    def never(*a, **k):
        raise AssertionError("--check rendered")

    monkeypatch.setattr(day_reels, "render_standalone_clip", never)
    args = _build_parser().parse_args(
        ["day-reels", "render-clip", "--check", "--source", str(source), "--out", str(out),
         "--quote", QUOTE, "--reel-platform", "facebook"]
    )  # fmt: skip
    rc = day_reels_handler.cmd_day_reels(args, config=None)
    text = capsys.readouterr().out
    assert rc == refusals.EXIT_FAULTS == 2
    assert text.count("-- fix:") == 3
    assert not out.exists()


def test_render_clip_check_says_ready_with_exit_zero(tmp_path, monkeypatch, capsys):
    source, out = _clip(tmp_path / "clip.mp4"), tmp_path / "out"
    monkeypatch.setattr(day_reels, "checked_place", _placed)
    monkeypatch.setattr(day_reels, "_clip_seconds", lambda p: 30.0)
    args = _build_parser().parse_args(
        ["day-reels", "render-clip", "--check", "--source", str(source), "--out", str(out)]
    )
    assert day_reels_handler.cmd_day_reels(args, config=None) == 0
    assert capsys.readouterr().out.strip() == "RENDER_CLIP ready"
    assert not out.exists()


# --- enqueue-asset ---------------------------------------------------------------------

DURATION = {"seconds": "30.0"}


@pytest.fixture(autouse=True)
def _fake_ffprobe(monkeypatch):
    real = subprocess.run

    def fake(cmd, **kwargs):
        if "ffprobe" not in str(cmd[0]):
            return real(cmd, **kwargs)
        return subprocess.CompletedProcess(
            cmd, returncode=0, stderr="",
            stdout=json.dumps(
                {
                    "format": {"duration": DURATION["seconds"]},
                    "streams": [
                        {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}
                    ],
                }
            ),
        )  # fmt: skip

    monkeypatch.setattr(subprocess, "run", fake)


def _reel(tmp_path, *, receipt=True) -> Path:
    path = tmp_path / "reel.mp4"
    path.write_bytes(b"reel bytes")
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
        "video": str(video), "platform": list(ALL), "at": AT, "display_timezone": "UTC",
        "metadata": None, "title": "Reel", "description": "d", "tag": ["ireland"],
        "receipt": None, "bundle_dir": None, "confirm": None, "apply": False, "shadow": False,
        "owner_platforms": None, "check": False,
    }  # fmt: skip
    fields.update(over)
    return SimpleNamespace(**fields)


def _config(tmp_path):
    return SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path / "queue")))


@pytest.fixture(autouse=True)
def _no_push(monkeypatch):
    sent = []
    from gomoveshift.cli.handlers import enqueue_asset

    monkeypatch.setattr(enqueue_asset, "_push_refusals", lambda video, found: sent.extend(found))
    return sent


def test_enqueue_lists_every_fault_at_once_and_writes_nothing(tmp_path, capsys):
    DURATION["seconds"] = "98.6"  # over Facebook's 90 s
    video = _reel(tmp_path, receipt=False)  # a hand trim: no render receipt
    args = _args(video, owner_platforms="JP said so", bundle_dir=str(tmp_path / "bundle"))
    rc = cmd_enqueue_asset(args, _config(tmp_path))
    out = capsys.readouterr().out
    assert rc == 2
    assert "a chat approval must read exactly" in out  # the owner's words
    assert "no record" in out  # no render receipt
    assert "Facebook reels allow 90 s" in out  # the platform limit
    assert out.count("-- fix:") >= 3
    assert not (tmp_path / "bundle").exists()
    assert not (tmp_path / "queue").exists()  # the queue was never opened


def test_enqueue_clean_check_is_ready_and_the_same_args_pass_the_run(tmp_path, capsys):
    DURATION["seconds"] = "30.0"
    video = _reel(tmp_path)
    assert cmd_enqueue_asset(_args(video, check=True), _config(tmp_path)) == 0
    assert capsys.readouterr().out.strip() == "ready"
    assert cmd_enqueue_asset(_args(video), _config(tmp_path)) == 0  # the dry run: no refusal
    assert "DRY RUN" in capsys.readouterr().out


def test_enqueue_check_never_writes_the_bundle_or_the_queue(tmp_path, capsys):
    DURATION["seconds"] = "30.0"
    video = _reel(tmp_path)
    confirm = review_hash("Reel", "d", ["ireland"], hashlib.sha256(video.read_bytes()).hexdigest())
    args = _args(video, check=True, apply=True, confirm=confirm, bundle_dir=str(tmp_path / "b"))
    assert cmd_enqueue_asset(args, _config(tmp_path)) == 0
    assert capsys.readouterr().out.strip() == "ready"
    assert not (tmp_path / "b").exists()
    assert not (tmp_path / "queue").exists()
    assert list(tmp_path.glob("*_publish_plan.json")) == []


def test_enqueue_check_without_at_never_opens_the_queue(tmp_path, capsys):
    DURATION["seconds"] = "30.0"
    assert cmd_enqueue_asset(_args(_reel(tmp_path), at=None, check=True), _config(tmp_path)) == 0
    assert not (tmp_path / "queue").exists()


def test_enqueue_check_exits_2_with_the_faults(tmp_path, capsys):
    DURATION["seconds"] = "98.6"
    rc = cmd_enqueue_asset(_args(_reel(tmp_path), check=True), _config(tmp_path))
    out = capsys.readouterr().out
    assert rc == 2
    assert "not ready" in out and "Facebook reels allow 90 s" in out
    assert not (tmp_path / "queue").exists()
