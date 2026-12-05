"""No burned line covers what a day reel is of: the place and site stack, the title card
and the quote each move off every person or animal the COCO detector finds."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from gomoveshift import reel_safe_zone
from gomoveshift.publishing import day_reels

REAL_FIND_SUBJECTS = day_reels.find_subjects  # conftest stubs it for every other test
FRAME = (1080, 1920)
W, H = FRAME
PLACE = "County Donegal"
TITLE = "Irish sheep"
FLAG = (260, 174)
# Sheep from half the height down past the zone's bottom, across the whole width.
SHEEP = (0.0, (0, round(H * 0.50), W, round(H * 0.70)))

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def _hits(box, subject):
    x, y, w, h = box
    sx0, sy0, sx1, sy1 = subject
    return x < sx1 and sx0 < x + w and y < sy1 and sy0 < y + h


def _stack(lift):
    return [day_reels.site_box(FRAME, lift), day_reels.place_box(PLACE, FRAME, lift)]


def _inside(box):
    x, y, w, h = box
    return reel_safe_zone.zone(*FRAME).contains((x, y, x + w, y + h))


def test_nothing_moves_when_the_clip_has_no_subject():
    assert day_reels.choose_stack_lift(FRAME, PLACE, ()) == 0
    assert day_reels.choose_title_top(FRAME, TITLE, FLAG, (), 0) is None


def test_the_place_and_site_rise_just_clear_of_the_subject():
    lift = day_reels.choose_stack_lift(FRAME, PLACE, (SHEEP,))
    assert lift > 0
    for box in _stack(lift):
        assert _inside(box)
        assert not _hits(box, SHEEP[1])
    # The lowest clear spot: one step lower would touch the sheep.
    step = max(1, round(H * day_reels._QUOTE_TOP_STEP))
    assert any(_hits(box, SHEEP[1]) for box in _stack(lift - step))


def test_the_title_card_moves_off_the_subject_and_the_stack():
    lift = day_reels.choose_stack_lift(FRAME, PLACE, (SHEEP,))
    top = day_reels.choose_title_top(FRAME, TITLE, FLAG, (SHEEP,), lift, PLACE)
    assert top is not None
    boxes = day_reels.text_boxes(FRAME, TITLE, PLACE, flag=FLAG, lift=lift, title_top=top)
    day_reels.check_text_boxes(boxes, FRAME)
    for name in ("flag", "title"):
        assert not _hits(boxes[name], SHEEP[1]), name
        for other in _stack(lift):
            x, y, w, h = other
            assert not _hits(boxes[name], (x, y, x + w, y + h)), name


def test_a_subject_after_the_title_card_does_not_move_it():
    later = (day_reels.TITLE_CARD_SECONDS + 1, SHEEP[1])
    assert day_reels.choose_title_top(FRAME, TITLE, FLAG, (later,), 0) is None


def test_the_quote_skips_a_quiet_band_over_the_subject():
    lines = 4
    block = day_reels.quote_region(W, H, lines, 0)[1]
    tops = day_reels.quote_candidate_tops(W, H, lines, PLACE)
    subject = (0, tops[0], W, tops[0] + 10)  # over the quietest band
    scores = {t: (10 if t == tops[0] else 50) for t in tops}
    top = day_reels.choose_quote_top(scores, block, FRAME, place=PLACE, avoid=(subject,))
    assert top != tops[0]
    assert top + block <= subject[1] or top >= subject[3]


def test_the_quote_is_refused_when_every_band_covers_the_subject():
    block = day_reels.quote_region(W, H, 4, 0)[1]
    scores = dict.fromkeys(day_reels.quote_candidate_tops(W, H, 4, PLACE), 10)
    with pytest.raises(ValueError, match="cover the subject"):
        day_reels.choose_quote_top(scores, block, FRAME, place=PLACE, avoid=((0, 0, W, H),))


def test_no_room_clear_of_the_subject_is_refused():
    everywhere = (0.0, (0, 0, W, H))
    with pytest.raises(ValueError, match="cover the subject"):
        day_reels.choose_stack_lift(FRAME, PLACE, (everywhere,))


def _grey_clip(path: Path, seconds: float) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         f"color=c=0x808080:s={W}x{H}:r=10:d={seconds:g}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )  # fmt: skip
    return path


def _band_spread(video: Path, t: float, y0: int, y1: int) -> int:
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-ss", f"{t:g}", "-i", str(video), "-frames:v", "1",
         "-vf", f"crop={W}:{y1 - y0}:0:{y0},format=gray", "-f", "rawvideo", "-"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    band = np.frombuffer(raw, np.uint8)
    return int(band.max()) - int(band.min())


@needs_ffmpeg
def test_the_burn_puts_no_ink_on_the_subject(tmp_path, monkeypatch):
    source = _grey_clip(tmp_path / "in.mp4", 4)
    band = (round(H * 0.45), reel_safe_zone.zone(*FRAME).bottom)
    plain = day_reels.burn_site_text(source, tmp_path / "plain.mp4", TITLE, place=PLACE)
    # Without a subject the place and site sit in that band: the check can see ink there.
    assert _band_spread(plain, 1, *band) > 40

    monkeypatch.setattr(
        day_reels,
        "find_subjects",
        lambda source, frame, detector=None: ((0.0, (0, band[0], W, H)),),
    )
    moved = day_reels.burn_site_text(source, tmp_path / "moved.mp4", TITLE, place=PLACE)
    for t in (1, 3.5):  # during the title card, and after it
        assert _band_spread(moved, t, *band) <= 6


class _FakeDetector:
    def __init__(self):
        self.shapes = []

    def detect(self, frame_bgr, conf):
        self.shapes.append(frame_bgr.shape)
        return [(10, 20, 30, 40)]


@needs_ffmpeg
def test_subjects_are_read_at_scan_size_and_scaled_to_the_frame(tmp_path):
    source = _grey_clip(tmp_path / "in.mp4", 1)
    detector = _FakeDetector()
    found = REAL_FIND_SUBJECTS(source, FRAME, detector=detector)
    scan_w = day_reels._SUBJECT_SCAN_W
    scan_h = round(scan_w * H / W / 2) * 2
    assert detector.shapes and set(detector.shapes) == {(scan_h, scan_w, 3)}
    assert [t for t, _ in found] == [i / day_reels._SUBJECT_FPS for i in range(len(found))]
    k, pad = W / scan_w, round(min(FRAME) * day_reels._SUBJECT_MARGIN)
    assert found[0][1] == (
        max(0, round(10 * k) - pad),
        max(0, round(20 * k) - pad),
        round(40 * k) + pad,
        round(60 * k) + pad,
    )


def test_subjects_are_never_guessed_without_the_model(monkeypatch, tmp_path):
    monkeypatch.setattr(day_reels, "_subject_model", lambda: None)
    with pytest.raises(RuntimeError, match="subject"):
        REAL_FIND_SUBJECTS(tmp_path / "in.mp4", FRAME)
