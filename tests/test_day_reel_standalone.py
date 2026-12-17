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


SOURCE_URL = "https://www.letras.com/flogging-molly/185677/"
QUOTE = "Don't let me die still wondering - Flogging Molly"
TITLE = "Assaranca Waterfall and Granny's Pass"


def _page(*lines):
    """A fetcher that serves a lyric page carrying ``lines`` (no network)."""
    body = "<html><body><p>" + "</p><p>".join(lines) + "</p></body></html>"
    return lambda url: body.encode()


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

    def refuse(source, out, place="", title="", country=None, quote="", as_shot=False, **_):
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
        quote=quote, quote_source=SOURCE_URL, quote_fetch=_page(quote), **kw,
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
        ({"quote": "word " * 30, "quote_source": SOURCE_URL}, "quote is over"),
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
         "--quote", "A quote - Someone", "--quote-source", SOURCE_URL, "--as-shot"]
    )  # fmt: skip
    assert handler.cmd_day_reels(args, config=None) == 0
    assert seen == {
        "place": "", "title": "Irish sheep", "country": "Ireland", "quote": "A quote - Someone",
        "as_shot": True, "quote_source": SOURCE_URL, "quote_shot": "", "shots": None,
        "platforms": ("facebook", "instagram", "youtube"),  # each one's limit is checked first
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


def _shots_file(tmp_path, rows=None):
    rows = rows or [
        {"label": "Assaranca Waterfall", "start": 0, "end": 9},
        {"label": "Granny's Pass", "start": 9, "end": 24},
    ]
    path = tmp_path / "shots.json"
    path.write_text(json.dumps(rows))
    return path


def test_a_title_that_fits_on_two_lines_is_accepted_and_sized_as_the_real_burn():
    # One line over the button column is unreadable; the queue-time burn lays it out
    # as sights_card_lines does, and render-clip's precheck now agrees.
    with pytest.raises(ValueError):
        day_reels.title_font_size(TITLE)
    day_reels._check_standalone_text(TITLE, "Ireland", "")  # no refusal
    lines = day_reels.sights_card_lines(TITLE)
    assert day_reels.title_lines_size(lines) > 0


def test_a_title_card_the_real_burn_would_refuse_is_still_refused(tmp_path):
    source = _clip(tmp_path / "clip.mp4")
    kw, calls = _kwargs(tmp_path)
    with pytest.raises(StandaloneRenderError, match="too long to read"):
        render_standalone_clip(source, tmp_path / "out", title="W" * 40, **kw)
    assert not calls["render"]


def test_quote_shot_sets_quote_at_and_the_receipt_records_window_and_source(tmp_path):
    from gomoveshift.publishing import reel_sights

    source = _clip(tmp_path / "clip.mp4")
    kw, calls = _kwargs(tmp_path)
    shots = reel_sights.parse_shots(json.loads(_shots_file(tmp_path).read_text()))
    receipt = render_standalone_clip(
        source, tmp_path / "out", title=TITLE, country="Ireland", quote=QUOTE,
        quote_shot="Granny's Pass", shots=shots, quote_source=SOURCE_URL,
        quote_fetch=_page("Don't let me die still wondering"), **kw,
    )  # fmt: skip
    want = reel_sights.quote_start_for(
        "Granny's Pass", shots, card_seconds=day_reels.TITLE_CARD_SECONDS,
        gap=day_reels.QUOTE_GAP_SECONDS, seconds=day_reels.QUOTE_SECONDS,
    )  # fmt: skip
    assert calls["render"][0]["quote_at"] == want
    assert receipt["quote_shot"] == "Granny's Pass"
    assert receipt["quote_window"] == list(day_reels.quote_window(at=want))
    assert receipt["quote_verification"]["url"] == SOURCE_URL
    assert len(receipt["quote_verification"]["sha256"]) == 64


@pytest.mark.parametrize(
    "over, match",
    [
        ({"quote_shot": "Nowhere"}, "not one of the reel's shots"),
        ({"quote_shot": "Granny's Pass", "quote": ""}, "--quote-shot needs --quote"),
        ({"quote_shot": "Granny's Pass", "shots": None}, "--quote-shot needs --shots"),
    ],
)
def test_quote_shot_misuse_is_refused_before_anything_runs(tmp_path, over, match):
    from gomoveshift.publishing import reel_sights

    source = _clip(tmp_path / "clip.mp4")
    kw, calls = _kwargs(tmp_path)
    args = dict(
        quote=QUOTE, quote_source=SOURCE_URL, quote_fetch=_page("Don't let me die still wondering"),
        shots=reel_sights.parse_shots(json.loads(_shots_file(tmp_path).read_text())),
    )  # fmt: skip
    args.update(over)
    with pytest.raises(StandaloneRenderError, match=match):
        render_standalone_clip(source, tmp_path / "out", **args, **kw)
    assert not calls["picture"] and not calls["render"]


def test_a_quote_with_no_source_is_refused_before_anything_runs(tmp_path):
    source = _clip(tmp_path / "clip.mp4")
    kw, calls = _kwargs(tmp_path)
    with pytest.raises(StandaloneRenderError, match="--quote-source"):
        render_standalone_clip(source, tmp_path / "out", quote=QUOTE, **kw)
    assert not calls["picture"] and not calls["render"]


def test_a_quote_not_on_its_source_page_is_refused_before_anything_runs(tmp_path):
    source = _clip(tmp_path / "clip.mp4")
    kw, calls = _kwargs(tmp_path)
    with pytest.raises(StandaloneRenderError, match="page carrying the exact words"):
        render_standalone_clip(
            source, tmp_path / "out", quote=QUOTE, quote_source=SOURCE_URL,
            quote_fetch=_page("Some other lyric entirely"), **kw,
        )  # fmt: skip
    assert not calls["picture"] and not calls["render"]


def test_cli_render_clip_loads_shots_prints_the_window_and_refuses_a_bad_shots_file(
    tmp_path, monkeypatch, capsys
):
    from gomoveshift.cli.handlers import day_reels as handler
    from gomoveshift.cli.parser import _build_parser as build_parser

    seen = {}

    def render(source, out, **kw):
        seen.update(kw)
        return {
            "output_sha256": "0" * 64, "place_shown": "", "notes": [], "title_card": "",
            "quote": kw["quote"], "quote_window": [10.0, 15.0],
            "quote_verification": {"url": SOURCE_URL},
        }  # fmt: skip

    monkeypatch.setattr(day_reels, "render_standalone_clip", render)
    base = ["day-reels", "render-clip", "--source", str(tmp_path / "c.mp4"),
            "--out", str(tmp_path / "o"), "--quote", QUOTE, "--quote-source", SOURCE_URL,
            "--quote-shot", "Granny's Pass"]  # fmt: skip
    args = build_parser().parse_args([*base, "--shots", str(_shots_file(tmp_path))])
    assert handler.cmd_day_reels(args, config=None) == 0
    assert [s.label for s in seen["shots"]] == ["Assaranca Waterfall", "Granny's Pass"]
    assert seen["quote_shot"] == "Granny's Pass"
    assert "RENDER_CLIP quote window: 10-15 s" in capsys.readouterr().out

    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    args = build_parser().parse_args([*base, "--shots", str(bad)])
    assert handler.cmd_day_reels(args, config=None) == 1
    assert "RENDER_CLIP refused" in capsys.readouterr().out


def test_a_request_source_record_is_checked_without_fetching_the_page(tmp_path):
    """The journal preview hands over the day reel request's source record (already
    verified when the quote was picked): it is checked with reel_quote.problems and
    recorded, and no page is fetched."""
    from tests._quote_helpers import quote_source

    source = _clip(tmp_path / "clip.mp4")
    kw, calls = _kwargs(tmp_path)

    def no_fetch(url):
        raise AssertionError(f"fetched {url}")

    receipt = render_standalone_clip(
        source, tmp_path / "out", quote="The sea runs on - Test Songwriter",
        quote_source=quote_source(), quote_fetch=no_fetch, quote_at=7.5, **kw,
    )  # fmt: skip
    assert receipt["quote_verification"] == quote_source()["verified"]
    assert calls["render"][-1]["quote_at"] == 7.5


def test_a_request_source_record_that_fails_its_gate_is_refused(tmp_path):
    from tests._quote_helpers import quote_source

    source = _clip(tmp_path / "clip.mp4")
    kw, calls = _kwargs(tmp_path)
    with pytest.raises(StandaloneRenderError, match="quote not verified"):
        render_standalone_clip(
            source, tmp_path / "out", quote="The sea runs on - Test Songwriter",
            quote_source=quote_source(verified=None), **kw,
        )  # fmt: skip
    assert not calls["picture"] and not calls["render"]
