"""Burned reel text never covers the clip's subject (owner, 2026-12-05, the sheep reel:
"the County Donegal line is pretty darn high ... the other at the top is pretty darn low
... we were supposed to deterministically find the focus of the reel and avoid those
spots"). The title sat at a fixed 26 % down and the place line at a fixed height just
above the caption band, so sheep in the middle of the frame were covered whatever they were.

The burns here read a real (synthetic) clip; the COCO detector is replaced by the
sheep's own boxes (:func:`_detects`), the boxes it returns for them, so the tests
check where the text goes, not the model (``test_day_reel_text_avoids_subject.py``
drives the real detector read).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from gomoveshift import reel_safe_zone, reel_subject
from gomoveshift.publishing import day_reels

FRAME = (360, 640)
FPS = 5
SECONDS = 9.0  # past the quote's window (3.5 s to 8.5 s after a title card)
QUOTE = "Solitude is an invitation for the soul to come alive."

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _field(seed: int = 3) -> np.ndarray:
    """A grassy field (green with grain) under a strip of sky: a phone landscape clip."""
    width, height = FRAME
    rng = np.random.default_rng(seed)
    img = np.empty((height, width, 3), np.int16)
    img[:] = (70, 120, 50)
    img += rng.integers(-18, 18, (height, width, 1), dtype=np.int16)
    img[: int(0.1 * height)] = (150, 180, 220)
    return np.clip(img, 0, 255).astype(np.uint8)


def _sheep(img: np.ndarray, flock) -> np.ndarray:
    """White sheep (``(x0, y0, x1, y1)`` boxes) painted onto ``img``."""
    out = img.copy()
    for x0, y0, x1, y1 in flock:
        out[y0:y1, x0:x1] = (235, 235, 228)
    return out


def _flock(top: float, bottom: float):
    """Three sheep side by side across the middle of the frame, ``top``..``bottom``
    (shares of the height): the subject's ground truth."""
    width, height = FRAME
    y0, y1 = round(top * height), round(bottom * height)
    return [(x, y0, x + 50, y1) for x in (95, 160, 225)]


def _clip(path: Path, frames) -> Path:
    """An H.264 clip of ``frames`` (RGB arrays) at :data:`FPS`."""
    width, height = FRAME
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24"]
    cmd += ["-s", f"{width}x{height}", "-r", str(FPS), "-i", "-", "-pix_fmt", "yuv420p"]
    data = b"".join(np.ascontiguousarray(f).tobytes() for f in frames)
    subprocess.run(cmd + [str(path)], input=data, check=True, capture_output=True)
    return path


def _still_clip(path: Path, flock) -> Path:
    frame = _sheep(_field(), flock)
    return _clip(path, [frame] * int(SECONDS * FPS))


def _detects(monkeypatch, flock, seconds: float = SECONDS):
    """The detector sees each sheep in ``flock`` in every sampled frame, its box grown
    by the detector's margin, as :func:`day_reels.find_subjects` returns them."""
    pad = round(min(FRAME) * day_reels._SUBJECT_MARGIN)
    width, height = FRAME
    found = tuple(
        (i / day_reels._SUBJECT_FPS,
         (max(0, x0 - pad), max(0, y0 - pad), min(width, x1 + pad), min(height, y1 + pad)))
        for i in range(int(seconds * day_reels._SUBJECT_FPS))
        for x0, y0, x1, y1 in flock
    )  # fmt: skip
    monkeypatch.setattr(day_reels, "find_subjects", lambda source, frame, detector=None: found)
    return found


def _burned_boxes(monkeypatch, source: Path, out: Path, **text):
    """Burn ``text`` over ``source``; the guard's box of every line the burn drew."""
    seen = []
    real = day_reels.site_text_filter

    def spy(*a, **kw):
        seen.append(real(*a, **kw))
        return seen[-1]

    monkeypatch.setattr(day_reels, "site_text_filter", spy)
    day_reels.burn_site_text(source, out, **text)
    return reel_safe_zone.text_boxes(seen[-1], *FRAME)


def _hits(box, flock) -> bool:
    x0, y0, x1, y1 = box
    return any(x0 <= b[2] and b[0] <= x1 and y0 <= b[3] and b[1] <= y1 for b in flock)


@needs_ffmpeg
@pytest.mark.parametrize(
    "where, band",
    [
        # Where the title card used to sit (26 % down, under the flag's room).
        ("upper", (0.36, 0.46)),
        # Where the place line and the site used to sit (just above the caption band).
        ("lower", (0.54, 0.63)),
    ],
)
def test_no_line_covers_the_sheep_and_all_stay_clear_of_the_platform_ui(
    tmp_path, monkeypatch, where, band
):
    flock = _flock(*band)
    source = _still_clip(tmp_path / f"{where}.mp4", flock)
    _detects(monkeypatch, flock)
    out = tmp_path / f"{where}-out.mp4"
    boxes = _burned_boxes(
        monkeypatch, source, out, title="Day 19", place="County Donegal", country="IE", quote=QUOTE
    )
    assert out.is_file()
    labels = [b.label for b in boxes]
    assert any("Day 19" in x for x in labels) and any("Donegal" in x for x in labels)
    assert any("Solitude" in x for x in labels) and any("gomoveshift" in x for x in labels)
    assert any("overlay" in x for x in labels), "the flag over the title, as on the sheep reel"
    area = reel_safe_zone.zone(*FRAME)
    for item in boxes:
        assert not _hits(item.box, flock), f"{item.label} {item.box} covers the sheep {flock}"
        assert area.contains(item.box), f"{item.label} {item.box} under the platforms' UI"


@needs_ffmpeg
def test_the_render_receipt_records_the_subject_and_each_chosen_band(tmp_path, monkeypatch):
    flock = _flock(0.54, 0.63)
    source = _still_clip(tmp_path / "lower.mp4", flock)
    found = _detects(monkeypatch, flock)
    report: dict = {}
    day_reels.burn_site_text(
        source, tmp_path / "o.mp4", "Day 19", place="County Donegal", quote=QUOTE, report=report
    )
    layout = report["text_layout"]
    subject = layout["subject"]["whole_reel"]
    # The box round every sheep the detector saw, over the whole reel.
    assert subject == [
        min(b[0] for _, b in found), min(b[1] for _, b in found),
        max(b[2] for _, b in found), max(b[3] for _, b in found),
    ]  # fmt: skip
    for name in ("site", "place", "title", "quote"):
        assert name in layout["bands"]
    assert layout["subject_clear"] is True
    assert layout["bands"]["quote"]["subject_px"] == 0
    assert layout["scan_fps"] == day_reels._SUBJECT_FPS >= 5
    assert layout["boxes_seen"] == len(found)
    json.dumps(layout)  # it goes into the receipt as it is


@needs_ffmpeg
def test_text_that_cannot_clear_the_subject_is_refused_never_encoded(tmp_path, monkeypatch):
    # A subject filling the whole safe zone: no band, wrap or alignment clears it.
    width, height = FRAME
    big = [(round(0.1 * width), round(0.13 * height), round(0.9 * width), round(0.67 * height))]
    source = _still_clip(tmp_path / "big.mp4", big)
    _detects(monkeypatch, big)
    out = tmp_path / "o.mp4"
    with pytest.raises(day_reels.SubjectCoveredError, match="touches the subject") as caught:
        day_reels.burn_site_text(source, out, "Day 19", place="County Donegal")
    assert not out.exists()
    assert caught.value.layout["subject_clear"] is False
    assert caught.value.layout["touching"]


def test_a_reel_whose_text_would_touch_the_subject_is_refused_with_its_layout(tmp_path):
    from tests.test_day_reels import FakeDrive, _request, _rows, _run

    record = {"subject": {"whole_reel": [0, 0, 1080, 1920]}, "subject_clear": False}

    def covering(source, output, mask, **shown):
        raise day_reels.SubjectCoveredError("text would cover the clip's subject", record)

    outcomes, _ = _run(tmp_path, FakeDrive({"day10.json": _request()}), renderer=covering)
    assert [o.state for o in outcomes] == ["refused"], "refused, so the alert path pushes it"
    assert "cover the clip's subject" in outcomes[0].reason
    assert _rows(tmp_path) == [], "never queued"
    ledgers = [json.loads(p.read_text()) for p in (tmp_path / "state").rglob("*.json")]
    refused = [d for d in ledgers if d.get("state") == "refused"]
    assert refused and refused[0]["text_layout"] == record


# --- a moving subject ---------------------------------------------------------------


def test_a_moving_subject_cannot_slip_between_samples():
    # A sheep walking down the frame: the hull over a window takes in the samples either
    # side of it, so wherever it is between two samples it is inside the box.
    samples = [
        reel_subject.Sample(t / 5, (100, 100 + 40 * t, 150, 140 + 40 * t)) for t in range(10)
    ]
    step = 1 / 5
    # Samples at 0.6, 0.8, 1.0, plus 0.4 and 1.2 either side.
    hull = reel_subject.hull(samples, 0.5, 1.0, step)
    assert hull == (100, 100 + 40 * 2, 150, 140 + 40 * 6)
    # A window between two samples: both of them.
    assert reel_subject.hull(samples, 0.65, 0.7, step) == (100, 100 + 40 * 3, 150, 140 + 40 * 4)
    # The burn's own hull steps by the detector's sampling interval.
    assert day_reels._subject_hull(samples, 0.65, 0.7) == reel_subject.hull(
        samples, 0.65, 0.7, 1 / day_reels._SUBJECT_FPS
    )
    assert reel_subject.hull([], 0, None) is None
    assert reel_subject.touches((0, 0, 10, 10), (10, 5, 20, 20)), "edge to edge touches"
    assert not reel_subject.touches((0, 0, 10, 10), (11, 0, 20, 10))


# --- the layout, on known subject boxes ---------------------------------------------------


def _samples(box, seconds=SECONDS, frame=FRAME):
    return [reel_subject.Sample(i / FPS, box) for i in range(int(seconds * FPS) + 1)]


def _layout_boxes(frame, layout, **text):
    vf = day_reels.site_text_filter(
        text.get("title", ""), text.get("place", ""), None, text.get("quote", ""),
        frame=frame, layout=layout,
    )  # fmt: skip
    return reel_safe_zone.check_filter_graph(vf, *frame)


@pytest.mark.parametrize("frame", [(1080, 1920), (720, 1280)])
@pytest.mark.parametrize("top, bottom", [(0.15, 0.3), (0.35, 0.45), (0.5, 0.66)])
def test_every_line_misses_a_full_width_subject_band(frame, top, bottom):
    width, height = frame
    subject = (0, round(top * height), width, round(bottom * height))
    text = {"title": "Day 19", "place": "County Donegal", "quote": QUOTE}
    layout, record = day_reels.plan_text_layout(frame, _samples(subject), **text)
    boxes = _layout_boxes(frame, layout, **text)
    for item in boxes:
        box = reel_subject.as_box(
            (item.box[0], item.box[1], item.box[2] - item.box[0], item.box[3] - item.box[1])
        )
        assert not reel_subject.touches(box, subject), (item.label, box, subject)
    day_reels._check_subject_clear(boxes, _samples(subject), record)
    assert record["subject_clear"] is True


def test_a_quote_wraps_narrower_to_sit_beside_a_tall_subject():
    # A tall subject down the right of the safe zone: the quote can't clear it at its
    # usual width anywhere, but narrower and on the left it does, at the same size.
    frame = (1080, 1920)
    subject = (560, 280, 1080, 1260)
    layout, record = day_reels.plan_text_layout(frame, _samples(subject), quote=QUOTE)
    assert layout.quote_width < day_reels._QUOTE_MAX_WIDTH and layout.quote_align == "left"
    assert record["bands"]["quote"]["subject_px"] == 0
    assert record["bands"]["quote"]["lines"] > len(day_reels.quote_lines(QUOTE))
    for item in _layout_boxes(frame, layout, quote=QUOTE):
        assert item.box[2] < 560 or "Solitude" not in item.label


def test_lines_stay_in_their_usual_places_when_the_subject_is_elsewhere():
    frame = (1080, 1920)
    subject = (100, 1500, 300, 1800)  # under the caption band, where no text goes
    text = {"title": "Day 19", "place": "County Donegal"}
    layout, _ = day_reels.plan_text_layout(frame, _samples(subject), **text)
    assert layout.stack_lift == 0 and layout.stack_align == "right"
    assert layout.title_top == round(1920 * day_reels._FLAG_TOP)
    assert layout.title_align == "centre" and layout.title_lines == ()


# --- the platforms' real interface: room beside and below the subject (owner, 2026-12-05) --


def _guard_boxes(frame, layout, **text):
    """``(label, (x0, y0, x1, y1))`` of every line the guard measures on ``layout``."""
    return [(item.label, item.box) for item in _layout_boxes(frame, layout, **text)]


def test_text_goes_below_a_subject_in_the_upper_half():
    # A subject from under the top bar to the middle, across the frame: under the old
    # ad margins (text only to 65 % down, the title over the subject) nothing could
    # go below it but the place and site; now the title and the quote do too.
    frame = (1080, 1920)
    subject = (0, 250, 1080, 900)
    text = {"title": "Day 19", "place": "County Donegal", "quote": QUOTE}
    layout, record = day_reels.plan_text_layout(frame, _samples(subject), **text)
    area = reel_safe_zone.zone(*frame)
    for label, box in _guard_boxes(frame, layout, **text):
        assert area.contains(box), (label, box)
        assert box[1] > subject[3], f"{label} {box} is below the subject"
    assert record["bands"]["title"]["subject_px"] == record["bands"]["quote"]["subject_px"] == 0
    day_reels._check_subject_clear(_layout_boxes(frame, layout, **text), _samples(subject), record)


def test_text_goes_beside_a_subject_down_the_left():
    # A tall subject down the left of the frame: every line sits to its right, inside
    # the zone and left of the button column at its own height.
    frame = (1080, 1920)
    subject = (0, 250, 300, 1480)
    text = {"title": "Day 19", "place": "County Donegal", "quote": QUOTE}
    layout, record = day_reels.plan_text_layout(frame, _samples(subject), **text)
    area = reel_safe_zone.zone(*frame)
    for label, box in _guard_boxes(frame, layout, **text):
        assert area.contains(box), (label, box)
        assert box[0] > subject[2], f"{label} {box} is beside the subject"
    day_reels._check_subject_clear(_layout_boxes(frame, layout, **text), _samples(subject), record)
    assert record["subject_clear"] is True


def test_the_gate_refuses_text_under_the_platforms_interface_too():
    # The guard runs before the subject gate: a line placed in the button column is
    # refused whatever the subject, so text never trades the subject for the buttons.
    area = reel_safe_zone.zone(1080, 1920)
    x, y = area.rails[0]
    vf = day_reels.site_text_filter(frame=(1080, 1920)) + (
        f",drawtext=fontfile='{day_reels.FONT_PATH}':text='x':fontsize=48:fontcolor=white"
        f":box=1:boxcolor=black@0.45:boxborderw=8:x='{x - 10}':y='{y + 20}'"
    )
    with pytest.raises(reel_safe_zone.SafeZoneError, match="button column"):
        reel_safe_zone.check_filter_graph(vf, 1080, 1920)
