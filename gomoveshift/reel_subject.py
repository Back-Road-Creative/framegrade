"""Boxes for a reel's subject over time, so burned text never covers it.

Owner, 2026-12-05, on the sheep reel: the place line and the title sat over the
sheep. "Find the focus of the reel deterministically and avoid those spots." Text
used to sit at fixed heights (the title at 26 % down, the place line just above the
caption band), so a subject in the middle of the frame was covered whatever it was.

The subject is every person or animal the day reel's COCO detector finds
(``day_reels.find_subjects``), one :class:`Sample` per box, sampled several times a
second. A line of text on screen from ``start`` to ``end`` must miss the :func:`hull`
of every box in that time with one sampling step either side included: anything
moving between two samples stays inside the box round both, so it cannot slip
between them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

#: ``(x0, y0, x1, y1)`` in pixels on the reel frame, right and bottom exclusive.
Box = Tuple[int, int, int, int]


@dataclass(frozen=True)
class Sample:
    """One subject box seen in the clip: the sampled frame's second and the box."""

    t: float
    box: Optional[Box]


def hull(
    samples: Sequence[Sample], start: float, end: Optional[float] = None, step: float = 0.0
) -> Optional[Box]:
    """The one box round every sample's subject from ``start - step`` to ``end + step``
    seconds (``end`` ``None``: the clip's end). With ``step`` the sampling interval, the
    sampled frames either side of the window are included, so a subject moving
    between them is inside the box. ``None`` when none of them has a subject."""
    low, high = start - step - 1e-6, None if end is None else end + step + 1e-6
    boxes = [
        s.box for s in samples if s.box is not None and s.t >= low and (high is None or s.t <= high)
    ]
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
