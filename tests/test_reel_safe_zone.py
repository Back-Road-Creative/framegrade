"""The one text rule for every element burned into a reel: inside the platforms' safe
zone, on a dark backing box, at a readable size, refused before any encode."""

import shutil
import subprocess

import pytest

from gomoveshift import reel_safe_zone as rsz
from gomoveshift.pipeline.ffmpeg_filters import FONT_PATH, escape_ffmpeg_text
from gomoveshift.pipeline.route_story.layout import SHORT_BOTTOM_SAFE_PX
from gomoveshift.publishing import day_reels

FRAME = (1080, 1920)
QUOTE = "Solitude is the garden where the mind walks free"
BACKED = ":box=1:boxcolor=black@0.45:boxborderw=8"


def _drawtext(x, y, size=48, extra=BACKED, text="gomoveshift.com"):
    return (
        f"drawtext=fontfile='{FONT_PATH}':text='{escape_ffmpeg_text(text)}'"
        f":fontsize={size}:fontcolor=white{extra}:x='{x}':y='{y}'"
    )


def test_the_zone_is_what_every_platforms_organic_interface_covers():
    # Intentionally changed (owner, 2026-12-05: "the safe area is too small"): the
    # zone was the platforms' ad margins (top 15 %, bottom 35 %, a full-height 17.8 %
    # strip on the right); it is now the union of what each app's interface covers on
    # an organic reel, with the button column as steps down the lower right.
    assert rsz.ZONE["top"] == 250 / 1920 and rsz.ZONE["bottom"] == 440 / 1920
    assert rsz.ZONE["left"] == rsz.ZONE["right"] == 0.06
    area = rsz.zone(*FRAME)
    assert (area.left, area.top, area.right, area.bottom) == (65, 250, 1015, 1480)
    assert area.rails == ((936, 499), (880, 1040), (850, 1130))
    assert (area.corner_left, area.corner_top) == (850, 499)
    assert day_reels.safe_zone(*FRAME) == (65, 250, 1015, 1480)
    assert rsz.bottom_margin_px(1920) == SHORT_BOTTOM_SAFE_PX == 440
    assert rsz.REEL_BOTTOM_SAFE == 440 / 1920
    # Larger than the ad zone it replaces: 950 x 1230 px against 823 x 960 px.
    assert (area.inner_width, area.bottom - area.top) == (950, 1230)


def test_each_platform_keeps_only_its_own_interface_clear():
    youtube = rsz.zone(*FRAME, platforms=["youtube"])
    instagram = rsz.zone(*FRAME, platforms=["instagram"])
    facebook = rsz.zone(*FRAME, platforms=["facebook"])
    assert (youtube.top, youtube.bottom, youtube.rails) == (240, 1480, ((936, 499), (850, 1130)))
    assert (instagram.top, instagram.bottom, instagram.rails) == (250, 1600, ((880, 1040),))
    assert (facebook.top, facebook.bottom, facebook.rails) == (240, 1620, ((920, 1130),))
    # A day reel posts to all three, so it keeps clear of all of them.
    assert set(day_reels.PLATFORMS) == set(rsz.PLATFORMS)
    assert rsz.zone(*FRAME, platforms=rsz.PLATFORMS) == rsz.zone(*FRAME)
    every = rsz.zone(*FRAME)
    for one in (youtube, instagram, facebook):
        assert every.top >= one.top and every.bottom <= one.bottom
        for x, y in one.rails:  # each platform's buttons are clear in the union
            assert not every.contains((x, y, x + 1, y + 1))
    with pytest.raises(ValueError):
        rsz.union([])


def test_the_right_side_above_the_buttons_is_open_and_the_buttons_are_not():
    area = rsz.zone(*FRAME)
    # Above the button column text may run to the 6 % edge (the old strip refused it).
    rsz.check_box("top right", (700, 300, 1015, 480), *FRAME)
    # Beside each step of the column it must stay left of that step.
    for x, y in area.rails:
        rsz.check_box("beside", (500, y + 10, x, y + 60), *FRAME)
        with pytest.raises(rsz.SafeZoneError, match="button column"):
            rsz.check_box("beside", (500, y + 10, x + 1, y + 60), *FRAME)


@pytest.mark.parametrize("edge", ["left", "top", "right", "bottom", "corner"])
@pytest.mark.parametrize("frame", [(1080, 1920), (720, 1280), (2160, 3840)])
def test_a_box_one_pixel_past_any_edge_is_refused(edge, frame):
    w, h = frame
    area = rsz.zone(w, h)
    mid_x, mid_y = (area.left + area.right) / 2, (area.top + area.bottom) / 2
    inside = {
        "left": (area.left, mid_y, mid_x, mid_y + 10),
        "top": (mid_x, area.top, mid_x + 10, mid_y),
        "right": (mid_x, area.top, area.right, area.corner_top),  # above the buttons
        "bottom": (mid_x - 10, mid_y, mid_x, area.bottom),
        "corner": (mid_x, mid_y, area.corner_left, area.bottom),
    }[edge]
    rsz.check_box("probe", inside, w, h)
    x0, y0, x1, y1 = inside
    past = {
        "left": (x0 - 1, y0, x1, y1),
        "top": (x0, y0 - 1, x1, y1),
        "right": (x0, y0, x1 + 1, y1),
        "bottom": (x0, y0, x1, y1 + 1),
        "corner": (x0, y0, x1 + 1, y1),
    }[edge]
    with pytest.raises(rsz.SafeZoneError, match="probe"):
        rsz.check_box("probe", past, w, h)


def test_every_day_reel_element_passes_the_graph_guard(tmp_path):
    from PIL import Image

    flag = tmp_path / "flag-IE.png"
    Image.new("RGBA", (96, 72), (0, 150, 80, 255)).save(flag)
    place = "Glenveagh National Park, County Donegal"
    for frame in [(1080, 1920), (720, 1280), (2160, 3840)]:
        vf = day_reels.site_text_filter("Day 19 Recap", place, flag, QUOTE, frame=frame)
        labels = [b.label for b in rsz.check_filter_graph(vf, *frame)]
        assert "overlay [gmsflag]" in labels
        words = " ".join(labels)
        for element in ("Day 19 Recap", "Glenveagh", "County Donegal", "gomoveshift.com"):
            assert element in words
        assert sum("Solitude" in w or "garden" in w or "mind" in w for w in labels) >= 2


def test_the_old_220_px_site_placement_is_refused():
    old = _drawtext(
        "w-text_w-w*0.18", "h-text_h-h*0.1146", size="'min(w,h)*0.045'"
    )  # today's size: only the place is wrong
    with pytest.raises(rsz.SafeZoneError, match="caption band"):
        rsz.check_filter_graph(old, *FRAME)


def test_text_in_the_button_column_is_refused():
    with pytest.raises(rsz.SafeZoneError, match="button column"):
        rsz.check_filter_graph(_drawtext("880-text_w", "1230-text_h"), *FRAME)


def test_text_without_a_dark_backing_box_is_refused():
    for extra in (
        "",
        ":box=1:boxcolor=white@0.6:boxborderw=8",
        ":box=1:boxcolor=black@0.2:boxborderw=8",
    ):
        with pytest.raises(rsz.SafeZoneError, match="backing"):
            rsz.check_filter_graph(_drawtext(400, 600, extra=extra), *FRAME)


def test_text_under_the_readable_size_is_refused():
    with pytest.raises(rsz.SafeZoneError, match="too small"):
        rsz.check_filter_graph(_drawtext(400, 600, size=30), *FRAME)
    rsz.check_filter_graph(_drawtext(400, 600, size=38), *FRAME)


def test_a_moving_or_unmeasurable_element_is_refused():
    with pytest.raises(rsz.SafeZoneError, match="not a fixed position|uses 't'"):
        rsz.check_filter_graph(_drawtext("400+t*10", 600), *FRAME)
    with pytest.raises(rsz.SafeZoneError, match="no fixed text"):
        rsz.check_filter_graph("drawtext=textfile=/tmp/x:x=400:y=600", *FRAME)
    with pytest.raises(rsz.SafeZoneError, match="no fixed size"):
        rsz.check_filter_graph("[in][logo]overlay=x=10:y=10", *FRAME)


@pytest.mark.parametrize("text", ["County Donegal", "it's 50% off: a\\b", "Día 3, Éire"])
def test_the_guard_reads_the_words_drawtext_burns(text):
    # As written in a graph: ``text='<escaped>'``.
    assert rsz.drawtext_text("'" + escape_ffmpeg_text(text) + "'") == text


def test_a_new_unguarded_filter_stops_the_burn_before_any_encode(tmp_path, monkeypatch):
    real = day_reels.site_text_filter
    monkeypatch.setattr(day_reels, "_frame_size", lambda source: FRAME)
    monkeypatch.setattr(
        day_reels,
        "site_text_filter",
        lambda *a, **k: real(*a, **k) + "," + _drawtext(400, 600, extra=""),
    )
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a))
    out = tmp_path / "out.mp4"
    with pytest.raises(RuntimeError, match="refused.*backing"):
        day_reels.burn_site_text(tmp_path / "in.mp4", out, place="County Donegal")
    assert calls == [] and not out.exists(), "nothing encoded"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_a_rendered_reel_has_no_ink_outside_the_zone(tmp_path):
    """Synthetic frame grabs: mid-grey 1080x1920, every element burned, every
    changed pixel at the title's and the quote's moments inside the zone."""
    import numpy as np

    src, out = tmp_path / "grey.mp4", tmp_path / "burned.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=0x808080:s=1080x1920:d=10",
         "-pix_fmt", "yuv420p", str(src)],
        check=True,
    )  # fmt: skip
    day_reels.burn_site_text(
        src, out, title="Day 19 Recap", place="Glenveagh National Park, County Donegal",
        quote=QUOTE,
    )  # fmt: skip
    area = rsz.zone(*FRAME)
    start, end = day_reels.quote_window(day_reels.TITLE_CARD_SECONDS)
    for moment in (1.0, (start + end) / 2):
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", f"{moment}", "-i", str(out), "-frames:v", "1",
             "-f", "rawvideo", "-pix_fmt", "gray", "-"],
            capture_output=True, check=True,
        ).stdout  # fmt: skip
        frame = np.frombuffer(raw, np.uint8).reshape(1920, 1080).astype(int)
        ys, xs = np.nonzero(np.abs(frame - 128) > 6)
        assert len(ys), "something was burned"
        assert xs.min() >= area.left and xs.max() < area.right
        assert ys.min() >= area.top and ys.max() < area.bottom
        for rail_x, rail_y in area.rails:
            low = ys >= rail_y
            assert not low.any() or xs[low].max() < rail_x, "clear of the button column"
