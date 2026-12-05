"""Where a reel's subject is, frame by frame, so burned text never covers it.

Owner, 2026-12-05, on the sheep reel: the place line and the title sat over the
sheep. "Find the focus of the reel deterministically and avoid those spots." Text
used to sit at fixed heights (the title at 26 % down, the place line just above the
caption band), so a subject in the middle of the frame was covered whatever it was.

The subject is found the way the photo reel finds where to move to
(``pipeline.photos.reel.saliency_map``: spectral residual plus colour contrast,
weighted toward the land under the sky), plus what moves between samples, on frames
read :data:`SCAN_FPS` times a second. In each frame the subject is the box round
every part of that map at :data:`SUBJECT_LEVEL` of its peak or more, padded by
:data:`SUBJECT_PAD`. A line of text on screen from ``start`` to ``end`` must miss the
:func:`hull` of every frame's box in that time, the frame before it and the frame
after it included: anything moving between two samples stays inside the box round
both, so it cannot slip between them. No network model and no randomness: the same
clip always gives the same boxes.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, List, Optional, Sequence, Tuple

#: Frames read per second of clip. A sheep walks about 1 m/s; at 5 a second it moves
#: 20 cm between samples, and the hull of neighbouring samples covers the path.
SCAN_FPS = 5
#: How far from the frame's typical level (its median) to its peak, saliency plus
#: motion, a part must reach to count as the subject.
SUBJECT_LEVEL = 0.5
#: Padding round the subject's box, as a share of the frame's width and height.
SUBJECT_PAD = 0.02
#: How much what moves counts against what stands out: equal shares.
MOTION_WEIGHT = 0.5
#: Least change (gray levels, after the frame's own typical change is taken off) that
#: counts as movement rather than sensor noise or a slight shake.
MOTION_FLOOR = 6.0
#: A frame whose luma spread is under this (gray levels) shows nothing: no subject.
FLAT_STD = 2.0
#: Least a frame's peak must stand out from its typical level, as a share of the peak,
#: for there to be a subject at all. An even texture (grass, stripes, noise) or a lone
#: horizon line measures 0.10-0.19; three sheep on grass 0.72-0.88. Under it the frame
#: has no subject, and the quote's own scene-detail check keeps text off busy bands.
MIN_STANDOUT = 0.3

#: ``(x0, y0, x1, y1)`` in pixels on the reel frame, right and bottom exclusive.
Box = Tuple[int, int, int, int]


@dataclass(frozen=True)
class Sample:
    """One sampled frame: its time in the clip and its subject's box (``None``: a flat
    frame with nothing in it)."""

    t: float
    box: Optional[Box]


def _gray(rgb):
    import cv2
    import numpy as np

    return cv2.cvtColor(np.ascontiguousarray(rgb[..., :3]), cv2.COLOR_RGB2GRAY).astype(np.float64)


def frame_density(rgb, previous=None):
    """``(density, gray)`` of one frame: :func:`saliency_map` (no edge taper) scaled
    to a peak of 1, plus :data:`MOTION_WEIGHT` of the change since ``previous`` (the
    last frame's ``gray``) where it stands out from the frame's typical change.
    ``density`` is ``None`` for a flat frame."""
    import cv2
    import numpy as np

    from .pipeline.photos.reel import saliency_map

    gray = _gray(rgb)
    if float(gray.std()) < FLAT_STD:
        return None, gray
    density, _ = saliency_map(rgb, edge_taper=False)
    density = density / max(float(density.max()), 1e-12)
    if previous is not None and previous.shape == gray.shape:
        change = cv2.GaussianBlur(np.abs(gray - previous), (0, 0), 2.0)
        change = np.clip(change - float(np.median(change)), 0, None)
        if float(change.max()) >= MOTION_FLOOR:
            moved = cv2.resize(change, density.shape[::-1], interpolation=cv2.INTER_AREA)
            density = density + MOTION_WEIGHT * moved / max(float(moved.max()), 1e-12)
    return density, gray


def subject_box(density, frame: Tuple[int, int]) -> Optional[Box]:
    """The box, in pixels on a ``frame`` (width, height), round every part of
    ``density`` :data:`SUBJECT_LEVEL` of the way from its median to its peak or more,
    padded by :data:`SUBJECT_PAD` and kept inside the frame. ``None`` for no density or
    one whose peak stands out less than :data:`MIN_STANDOUT`."""
    import numpy as np

    if density is None or float(density.max()) <= 0:
        return None
    # Measured up from the frame's typical level, so a long even edge that spans the
    # frame (a horizon, a wall top) stays scenery while what stands out is boxed.
    floor = float(np.median(density))
    peak = float(density.max())
    if (peak - floor) / peak < MIN_STANDOUT:
        return None
    rows, cols = np.nonzero(density >= floor + SUBJECT_LEVEL * (peak - floor))
    h, w = density.shape
    width, height = frame
    pad_x, pad_y = SUBJECT_PAD * width, SUBJECT_PAD * height
    x0 = int(max(0, np.floor(cols.min() * width / w - pad_x)))
    y0 = int(max(0, np.floor(rows.min() * height / h - pad_y)))
    x1 = int(min(width, np.ceil((cols.max() + 1) * width / w + pad_x)))
    y1 = int(min(height, np.ceil((rows.max() + 1) * height / h + pad_y)))
    return x0, y0, x1, y1


def track(frames: Iterable[Tuple[float, object]], frame: Tuple[int, int]) -> List[Sample]:
    """One :class:`Sample` per ``(t, rgb)`` frame, in order."""
    samples, previous = [], None
    for t, rgb in frames:
        density, previous = frame_density(rgb, previous)
        samples.append(Sample(round(float(t), 3), subject_box(density, frame)))
    return samples


def scan_size(frame: Tuple[int, int]) -> Tuple[int, int]:
    """``(width, height)`` frames are read at: the saliency map's width, even sides."""
    from .pipeline.photos.reel import REEL_ANALYSIS_WIDTH

    width, height = frame
    return REEL_ANALYSIS_WIDTH, max(8, round(height * REEL_ANALYSIS_WIDTH / width / 2) * 2)


def read_frames(source: Path, frame: Tuple[int, int], fps: int = SCAN_FPS) -> Iterator:
    """``(t, rgb)`` for the frames of ``source`` at ``fps``, small (:func:`scan_size`),
    streamed from ffmpeg (it applies a phone clip's rotation, as the burn does).
    Raises ``RuntimeError`` when ffmpeg cannot read it."""
    import numpy as np

    sw, sh = scan_size(frame)
    cmd = ["ffmpeg", "-nostats", "-loglevel", "error", "-i", str(source), "-an"]
    cmd += ["-vf", f"fps={fps},scale={sw}:{sh}:flags=area,format=rgb24"]
    cmd += ["-f", "rawvideo", "-"]
    size = sw * sh * 3
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)  # noqa: S603
    count = 0
    try:
        while True:
            raw = proc.stdout.read(size)
            if len(raw) < size:
                break
            yield count / fps, np.frombuffer(raw, np.uint8).reshape(sh, sw, 3)
            count += 1
    finally:
        proc.stdout.close()
        err = proc.stderr.read().decode("utf-8", "replace")[-400:]
        proc.stderr.close()
        code = proc.wait()
    if code != 0 or count == 0:
        raise RuntimeError(f"could not read the clip's frames for its subject (rc={code}): {err}")


def track_clip(source: Path, frame: Tuple[int, int]) -> List[Sample]:
    """Every sampled frame's subject over the whole of ``source`` (see the module)."""
    return track(read_frames(source, frame), frame)


def hull(samples: Sequence[Sample], start: float, end: Optional[float] = None) -> Optional[Box]:
    """The one box round every sample's subject from ``start`` to ``end`` seconds
    (``None``: the clip's end), the last sample before ``start`` and the first after
    ``end`` included. ``None`` when none of them has a subject."""
    inside = [i for i, s in enumerate(samples) if s.t >= start and (end is None or s.t <= end)]
    if inside:
        first, last = max(0, inside[0] - 1), min(len(samples) - 1, inside[-1] + 1)
    else:  # a window shorter than the sampling step: the samples either side of it
        after = next((i for i, s in enumerate(samples) if s.t > start), len(samples))
        first, last = max(0, after - 1), min(len(samples) - 1, after)
    boxes = [s.box for s in samples[first : last + 1] if s.box is not None]
    if not boxes:
        return None
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def as_box(rect: Sequence[float]) -> Box:
    """An ``(x, y, w, h)`` rectangle as a :data:`Box` (outward to whole pixels)."""
    x, y, w, h = rect
    return int(x // 1), int(y // 1), int(-(-(x + w) // 1)), int(-(-(y + h) // 1))


def overlap(a: Optional[Box], b: Optional[Box]) -> int:
    """Pixels two boxes share (0 when either is ``None`` or they are apart)."""
    if a is None or b is None:
        return 0
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def touches(a: Optional[Box], b: Optional[Box]) -> bool:
    """True when the boxes share any pixel or sit edge to edge."""
    if a is None or b is None:
        return False
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]
