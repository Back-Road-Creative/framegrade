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


# --- the stack moves between shots when no one position clears the whole reel ------------

from gomoveshift import reel_subject  # noqa: E402  (kept beside the tests that use it)

# Day 21 (98.6 s, 1080x1920): per-shot subject hulls measured with find_subjects.
_DAY21_SHOTS = (
    (0.0, 26.933, (209, 0, 701, 559)),
    (26.933, 35.533, (157, 205, 1080, 1159)),
    (35.533, 75.733, None),
    (75.733, 82.333, None),
    (82.333, 98.6, (0, 541, 1080, 1405)),
)


def _day21_samples():
    fps = day_reels._SUBJECT_FPS
    return [
        reel_subject.Sample(i / fps, box)
        for start, end, box in _DAY21_SHOTS
        if box is not None
        for i in range(round(start * fps), round(end * fps))
    ]


def _stack_boxes(layout):
    return {
        "site": day_reels.site_box(FRAME, layout=layout),
        "place": day_reels.place_box(PLACE, FRAME, layout=layout),
    }


def test_the_stack_moves_between_shots_when_no_one_position_clears_the_reel():
    samples = _day21_samples()
    whole = reel_subject.hull(samples, 0, None)
    assert whole == (0, 0, 1080, 1405)
    layout, record = day_reels.plan_text_layout(FRAME, samples, title="Day 21", place=PLACE)
    segments = layout.stack_segments
    assert len(segments) > 1
    # On screen the whole reel: no gap, from 0 to the end.
    assert segments[0][0] == 0 and segments[-1][1] is None
    for (_, end, _), (start, _, _) in zip(segments, segments[1:]):
        assert end == start
    step = 1 / day_reels._SUBJECT_FPS
    for start, end, seg in segments:
        subject = reel_subject.hull(samples, start, end, step)
        for name, box in _stack_boxes(seg).items():
            assert _inside(box), (start, name)
            if subject:
                assert not _hits(box, subject), (start, end, name, box, subject)
    assert record["bands"]["stack_segments"][0]["start"] == 0
    assert len(record["bands"]["stack_segments"]) == len(segments)
    assert record["bands"]["stack_subject_px"] == 0
    # The burned graph shows every segment under its own window and the gate passes.
    vf = day_reels.site_text_filter("Day 21", PLACE, None, frame=FRAME, layout=layout)
    boxes = reel_safe_zone.check_filter_graph(vf, *FRAME)
    assert "gte(t," in vf and "between(t," in vf
    day_reels._check_subject_clear(boxes, samples, record)
    assert record["subject_clear"] is True
    # The title card keeps clear of the stack segments on screen with it.
    title = day_reels.text_boxes(FRAME, "Day 21", layout=layout)["title"]
    for start, end, seg in segments:
        if start < day_reels.TITLE_CARD_SECONDS:
            for x, y, w, h in _stack_boxes(seg).values():
                assert not _hits(title, (x, y, x + w, y + h)), (start, title)


def test_the_stack_moves_at_the_callers_shot_boundaries():
    samples = _day21_samples()
    cuts = [26.933, 35.533, 75.733, 82.333]
    layout, _ = day_reels.plan_text_layout(FRAME, samples, place=PLACE, cuts=cuts)
    assert {start for start, _, _ in layout.stack_segments} <= {0.0, *cuts}


def test_the_gate_still_refuses_a_segment_with_no_clear_position():
    wall = [reel_subject.Sample(i / 5, (0, 0, W, H)) for i in range(0, 100)]
    layout, record = day_reels.plan_text_layout(FRAME, wall, place=PLACE)
    vf = day_reels.site_text_filter("", PLACE, None, frame=FRAME, layout=layout)
    boxes = reel_safe_zone.check_filter_graph(vf, *FRAME)
    with pytest.raises(day_reels.SubjectCoveredError):
        day_reels._check_subject_clear(boxes, wall, record)


def test_one_position_stays_one_position_when_the_whole_reel_clears():
    samples = [reel_subject.Sample(i / 5, (209, 0, 701, 559)) for i in range(0, 100)]
    layout, record = day_reels.plan_text_layout(FRAME, samples, title="Day 21", place=PLACE)
    assert layout.stack_segments == ()
    assert "stack_segments" not in record["bands"]
    vf = day_reels.site_text_filter("Day 21", PLACE, None, frame=FRAME, layout=layout)
    assert "gte(t," not in vf and vf.count("enable=") == vf.count("lt(t,")
