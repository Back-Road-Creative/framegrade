"""Every burned text element of a day reel sits inside the app safe zone, on a backing box."""

import pytest

from gomoveshift.publishing import day_reels

FRAMES = [(1080, 1920), (720, 1280), (2160, 3840)]
QUOTE = "Solitude is the garden where the mind walks free"
PLACE = "County Donegal"


def _flag(tmp_path):
    from PIL import Image

    path = tmp_path / "flag-IE.png"
    Image.new("RGBA", (96, 72), (0, 150, 80, 255)).save(path)
    return path


def test_safe_zone_at_1080x1920_is_the_stricter_of_youtube_and_meta():
    assert day_reels.safe_zone(1080, 1920) == (65, 288, 888, 1248)


@pytest.mark.parametrize("frame", FRAMES)
def test_every_element_box_is_inside_the_zone(frame, tmp_path):
    flag = (round(frame[0] * 0.24), round(frame[0] * 0.24 * 0.75))
    boxes = day_reels.text_boxes(frame, "Day 18 Recap", PLACE, QUOTE, None, flag)
    assert set(boxes) == {"site", "place", "title", "flag", "quote"}
    day_reels.check_text_boxes(boxes, frame)  # raises when any crosses
    left, top, right, bottom = day_reels.safe_zone(*frame)
    for x, y, w, h in boxes.values():
        assert left <= x and top <= y and x + w <= right and y + h <= bottom


@pytest.mark.parametrize("frame", FRAMES)
def test_long_title_and_place_shrink_to_stay_inside(frame):
    boxes = day_reels.text_boxes(frame, "x" * 40, "y" * 40, QUOTE)
    day_reels.check_text_boxes(boxes, frame)


def test_site_filter_refuses_a_box_that_crosses_the_zone():
    with pytest.raises(ValueError, match="quote.*crosses the safe zone"):
        day_reels.site_text_filter(quote=QUOTE, quote_top=100)
    with pytest.raises(ValueError, match="quote.*crosses the safe zone"):
        day_reels.site_text_filter(quote=QUOTE, quote_top=1200)


def test_check_text_boxes_names_the_element():
    with pytest.raises(ValueError, match="place box"):
        day_reels.check_text_boxes({"place": (10, 400, 100, 40)}, (1080, 1920))


def test_site_sits_on_the_bottom_edge_with_place_stacked_above_it():
    site = day_reels.site_box((1080, 1920))
    place = day_reels.place_box(PLACE, (1080, 1920))
    assert site[1] + site[3] == 1248 and site[0] + site[2] == 888
    assert place[1] + place[3] < site[1], "place ends above the site box"
    assert place[0] + place[2] == 888


def test_place_and_site_have_the_quotes_dark_backing():
    vf = day_reels.site_text_filter(place=PLACE)
    for part in vf.split(",drawtext=")[0:]:
        assert f"box=1:boxcolor=black@{day_reels._QUOTE_SCRIM_FLOOR:g}:boxborderw=" in part
    assert vf.count("box=1") == 2


def test_site_text_is_not_smaller_than_the_place_line():
    assert day_reels._SITE_FONT_SIZE >= day_reels._PLACE_FONT_SIZE
    for place in (PLACE, "x" * 40):
        assert day_reels._SITE_FONT_SIZE >= day_reels.place_font_size(place)


def test_quote_stays_clear_of_the_stack_and_below_the_top():
    low, high = day_reels._quote_safe_zone(1080, 1920)
    assert low >= 288
    assert high <= day_reels.place_box("x", (1080, 1920))[1]
