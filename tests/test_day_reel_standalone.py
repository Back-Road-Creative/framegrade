"""``day-reels render-clip``: a standalone phone reel for the owner to watch.

The clip goes through the same steps as a day reel's (place check, stabilise and
grade, render, location check, vertical Short) with no journal day and no
Day N card, and leaves a receipt whose ``privacy`` block ``enqueue-asset --receipt``
reads. Nothing is queued."""

from __future__ import annotations

import json
import shutil
import subprocess
from contextlib import contextmanager

import pytest

from gomoveshift.publishing import asset_plan, day_reels
from gomoveshift.publishing.dispatch import PRIVACY_REQUIRED_CLASSES, PRIVACY_VERIFIED
from gomoveshift.publishing.day_reels import StandaloneRenderError, render_standalone_clip
from gomoveshift.pipeline.orchestrator_lock import GpuLockBusyError

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _clip(path, size="360x640", seconds=2):
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
            "-i", f"color=c=green:s={size}:d={seconds}", "-pix_fmt", "yuv420p", str(path),
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    return path


def _verified():
    return {name: {"state": PRIVACY_VERIFIED} for name in PRIVACY_REQUIRED_CLASSES}


@contextmanager
def _free_lock():
    yield


@contextmanager
def _busy_lock():
    raise GpuLockBusyError("backlog render")
    yield  # pragma: no cover


def _copy_renderer(calls):
    def render(source, output, mask, **shown):
        calls.append(shown)
        shutil.copyfile(source, output)
        return {
            "site_text": day_reels.SITE_TEXT,
            "title_card": "",
            **shown,
            "audio": {"checked": True},
        }

    return render


def _steps(calls):
    def prepare(source, work):
        calls.append(source.name)
        return source, {"stabilise": {"kept": True}, "grade": {"applied": True}}

    return prepare


def _kwargs(tmp_path, **over):
    calls = {"render": [], "picture": []}
    kw = dict(
        privacy_reporter=_verified,
        renderer=_copy_renderer(calls["render"]),
        gpu_lock=_free_lock,
        location_check=lambda path: True,
        place_check=lambda source, place: ("Co. Donegal", "" if place else "county shown"),
        picture_steps=_steps(calls["picture"]),
    )
    kw.update(over)
    return kw, calls


def test_renders_with_no_day_card_and_writes_an_enqueue_asset_receipt(tmp_path):
    source = _clip(tmp_path / "20261205_105307.mp4")
    kw, calls = _kwargs(tmp_path)
    receipt = render_standalone_clip(source, tmp_path / "out", **kw)

    output = tmp_path / "out" / "short_01.mp4"
    assert output.is_file()
    assert calls["picture"] == ["20261205_105307.mp4"]  # stabilised and graded first
    assert calls["render"] == [{"place": "Co. Donegal"}]  # no title: no Day N card
    on_disk = json.loads((tmp_path / "out" / "short_01.receipt.json").read_text())
    assert on_disk == receipt
    assert receipt["schema"] == day_reels.STANDALONE_RECEIPT_SCHEMA
    assert receipt["place_shown"] == "Co. Donegal"
    assert receipt["notes"] == ["county shown"]
    assert receipt["evidence"]["picture"]["stabilise"] == {"kept": True}
    assert receipt["route"] == "gpu"
    assert len(receipt["output_sha256"]) == 64
    # enqueue-asset reads the receipt's privacy block as verified, not inconclusive.
    wrapped = asset_plan._normalize_attestation(receipt["privacy"])
    assert {c["state"] for c in wrapped["classes"].values()} == {PRIVACY_VERIFIED}
    assert not list((tmp_path / "out").glob(".standalone-*"))  # work folder removed


def test_a_busy_gpu_renders_on_the_cpu(tmp_path):
    source = _clip(tmp_path / "clip.mp4")
    cpu = []
    kw, calls = _kwargs(tmp_path, gpu_lock=_busy_lock, cpu_renderer=_copy_renderer(cpu))
    receipt = render_standalone_clip(source, tmp_path / "out", place="Glenties", **kw)
    assert receipt["route"] == "cpu"
    assert cpu and not calls["render"]


def test_an_unverified_privacy_class_never_refuses_a_render(tmp_path):
    """Blur is off (owner, 2026-12-05): no class can be verified, and no render waits
    for it. The receipt still records the classes as they are."""
    source = _clip(tmp_path / "clip.mp4")

    def unverified():
        return {name: {"state": "inconclusive"} for name in PRIVACY_REQUIRED_CLASSES}

    kw, calls = _kwargs(tmp_path, privacy_reporter=unverified)
    receipt = render_standalone_clip(source, tmp_path / "out", **kw)
    assert calls["picture"] and calls["render"]
    assert (tmp_path / "out" / "short_01.mp4").is_file()
    assert {c["state"] for c in receipt["privacy"]["classes"].values()} == {"inconclusive"}


def test_no_libvidstab_renders_the_clip_as_shot_and_says_so(tmp_path):
    from gomoveshift.pipeline.stabilize import StabilizeUnavailableError

    source = _clip(tmp_path / "clip.mp4")

    def no_vidstab(source, work):
        raise StabilizeUnavailableError("ffmpeg has no vidstabdetect")

    kw, calls = _kwargs(tmp_path, picture_steps=no_vidstab)
    receipt = render_standalone_clip(source, tmp_path / "out", **kw)
    assert calls["render"]  # an enhancement never holds the reel
    assert receipt["evidence"]["picture"] == {"failed": "ffmpeg has no vidstabdetect"}
    assert "phone clip used as shot: ffmpeg has no vidstabdetect" in receipt["notes"]


def test_location_metadata_left_in_refuses_and_removes_the_render(tmp_path):
    source = _clip(tmp_path / "clip.mp4")
    kw, _ = _kwargs(tmp_path, location_check=lambda path: False)
    with pytest.raises(StandaloneRenderError, match="location metadata"):
        render_standalone_clip(source, tmp_path / "out", **kw)
    assert not (tmp_path / "out" / "short_01.mp4").exists()
    assert not (tmp_path / "out" / "short_01.receipt.json").exists()


def test_a_landscape_clip_is_refused(tmp_path):
    source = _clip(tmp_path / "wide.mp4", size="640x360")
    kw, _ = _kwargs(tmp_path)
    with pytest.raises(StandaloneRenderError, match="vertical"):
        render_standalone_clip(source, tmp_path / "out", **kw)
    assert not (tmp_path / "out" / "short_01.mp4").exists()


def test_a_failed_privacy_render_refuses(tmp_path):
    source = _clip(tmp_path / "clip.mp4")

    def broken(source, output, mask, **shown):
        raise RuntimeError("detector crashed")

    kw, _ = _kwargs(tmp_path, renderer=broken)
    with pytest.raises(StandaloneRenderError, match="privacy render failed: detector crashed"):
        render_standalone_clip(source, tmp_path / "out", **kw)


def test_a_missing_clip_is_refused(tmp_path):
    kw, _ = _kwargs(tmp_path)
    with pytest.raises(StandaloneRenderError, match="no clip"):
        render_standalone_clip(tmp_path / "nope.mp4", tmp_path / "out", **kw)


def test_cli_render_clip_needs_source_and_out(capsys):
    from gomoveshift.cli.handlers import day_reels as handler
    from gomoveshift.cli.parser import _build_parser as build_parser

    args = build_parser().parse_args(["day-reels", "render-clip"])
    assert handler.cmd_day_reels(args, config=None) == 2
    assert "needs --source" in capsys.readouterr().out


def test_cli_render_clip_reports_a_refusal(tmp_path, monkeypatch, capsys):
    from gomoveshift.cli.handlers import day_reels as handler
    from gomoveshift.cli.parser import _build_parser as build_parser

    def refuse(source, out, place="", title="", country=None, quote="", as_shot=False):
        assert (place, title, country, quote) == ("Glenties", "", None, "")
        raise StandaloneRenderError("location metadata is still present in the render")

    monkeypatch.setattr(day_reels, "render_standalone_clip", refuse)
    args = build_parser().parse_args(
        ["day-reels", "render-clip", "--source", str(tmp_path / "c.mp4"),
         "--out", str(tmp_path / "o"), "--place", "Glenties"]
    )  # fmt: skip
    assert handler.cmd_day_reels(args, config=None) == 1
    assert (
        "RENDER_CLIP refused: location metadata is still present in the render"
        in capsys.readouterr().out
    )


def test_title_card_flag_and_quote_go_to_the_render_and_the_receipt(tmp_path):
    source = _clip(tmp_path / "clip.mp4")
    kw, calls = _kwargs(tmp_path)
    quote = "Sheep ate the grass and the grass grew greener - Joseph Campbell"
    receipt = render_standalone_clip(
        source, tmp_path / "out", title="Donegal welcoming committee", country="Ireland",
        quote=quote, **kw,
    )  # fmt: skip
    assert calls["render"] == [
        {
            "place": "Co. Donegal",
            "title": "Donegal welcoming committee",
            "country": "Ireland",
            "quote": quote,
        }
    ]
    assert receipt["title_card"] == "Donegal welcoming committee"
    assert receipt["country"] == "Ireland"
    assert receipt["quote"] == quote


def test_a_flag_without_a_title_card_is_refused_before_anything_runs(tmp_path):
    source = _clip(tmp_path / "clip.mp4")
    kw, calls = _kwargs(tmp_path)
    with pytest.raises(StandaloneRenderError, match="needs a title card"):
        render_standalone_clip(source, tmp_path / "out", country="Ireland", **kw)
    assert not calls["picture"] and not calls["render"]


@pytest.mark.parametrize(
    "over, match",
    [
        ({"title": "x" * (day_reels.MAX_TITLE_CARD_CHARS + 1)}, "title card is over"),
        ({"quote": "word " * 30}, "quote is over"),
    ],
)
def test_text_a_day_reel_would_refuse_is_refused_before_anything_runs(tmp_path, over, match):
    source = _clip(tmp_path / "clip.mp4")
    kw, calls = _kwargs(tmp_path)
    with pytest.raises(StandaloneRenderError, match=match):
        render_standalone_clip(source, tmp_path / "out", **over, **kw)
    assert not calls["picture"] and not calls["render"]


def test_cli_render_clip_passes_title_country_and_quote(tmp_path, monkeypatch, capsys):
    from gomoveshift.cli.handlers import day_reels as handler
    from gomoveshift.cli.parser import _build_parser as build_parser

    seen = {}

    def render(source, out, **kw):
        seen.update(kw)
        return {
            "output_sha256": "0" * 64, "place_shown": "County Donegal", "notes": [],
            "title_card": kw["title"], "quote": kw["quote"],
        }  # fmt: skip

    monkeypatch.setattr(day_reels, "render_standalone_clip", render)
    args = build_parser().parse_args(
        ["day-reels", "render-clip", "--source", str(tmp_path / "c.mp4"),
         "--out", str(tmp_path / "o"), "--title", "Irish sheep", "--country", "Ireland",
         "--quote", "A quote - Someone", "--as-shot"]
    )  # fmt: skip
    assert handler.cmd_day_reels(args, config=None) == 0
    assert seen == {
        "place": "", "title": "Irish sheep", "country": "Ireland", "quote": "A quote - Someone",
        "as_shot": True,
    }  # fmt: skip
    out = capsys.readouterr().out
    assert "RENDER_CLIP title card: Irish sheep" in out
    assert "RENDER_CLIP quote: A quote - Someone" in out


def test_as_shot_skips_stabilise_and_grade(tmp_path):
    source = _clip(tmp_path / "clip.mp4")
    kw, calls = _kwargs(tmp_path)
    receipt = render_standalone_clip(source, tmp_path / "out", as_shot=True, **kw)
    assert calls["picture"] == []  # never stabilised or graded twice
    assert calls["render"]
    assert receipt["evidence"]["picture"]["skipped"].startswith("as shot")
    assert not any("used as shot" in n for n in receipt["notes"])
