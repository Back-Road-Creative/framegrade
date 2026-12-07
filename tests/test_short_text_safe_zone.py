"""A drive Short's burned text (place line, YouTube CTA, site text) must sit inside every
platform's safe zone on a dark backing box, the rule day reels already meet. Shorts are
re-posted as FB/IG/YT reels, so text under the platform UI or unreadable over the scene
reaches every surface (owner gap check, 2026-12-07)."""

import pytest

from gomoveshift import reel_safe_zone
from gomoveshift.pipeline import shorts_extractor
from gomoveshift.pipeline.ffmpeg_filters import WEBSITE_TEXT, build_ost_filter

W, H = shorts_extractor.DEFAULT_OUTPUT_WIDTH, shorts_extractor.DEFAULT_OUTPUT_HEIGHT


@pytest.mark.parametrize(
    "location",
    ["West Cork", "Skibbereen, County Cork, Ireland along the long harbour road at dusk"],
)
@pytest.mark.parametrize("duration", [8.0, 30.0, 59.0])
def test_every_short_text_is_inside_the_safe_zone_on_a_backing_box(location, duration):
    boxes = reel_safe_zone.check_filter_graph(build_ost_filter(location, "", duration), W, H)
    assert boxes
    if duration > 5.0:
        assert any(WEBSITE_TEXT in b.label for b in boxes)


def test_an_unsafe_short_graph_is_refused_before_ffmpeg(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(shorts_extractor.subprocess, "run", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(
        shorts_extractor,
        "build_ost_filter",
        lambda *a, **k: "drawtext=fontfile='x.ttf':text='Hidden':fontsize=60:x=20:y=1880",
    )
    with pytest.raises(reel_safe_zone.SafeZoneError):
        shorts_extractor.render_short_ffmpeg(
            tmp_path / "src.mp4",
            tmp_path / "short_01_rank1.mp4",
            0.0,
            20.0,
            "West Cork",
            src_width=3840,
            src_height=2160,
            use_nvenc=True,
        )
    assert calls == []


def test_a_cached_short_burned_before_the_safe_zone_rule_re_renders():
    legacy = __import__("hashlib").sha256(b"West Cork\x00\x000.0000:20.0000").hexdigest()
    assert shorts_extractor._short_ost_fingerprint("West Cork", "", 0.0, 20.0) != legacy
