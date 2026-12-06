"""Driving stretches of a mixed walk-and-drive day (``film.py --fast-driving``).

A day often starts with a drive to the trailhead. With ``--fast-driving`` the
film keeps that drive on the map but plays it fast (``assembly.plan_map_pacing``)
so it takes a few seconds, then walks at the film's normal pace.

A driving stretch is found by speed alone: consecutive GPS edges at or above
``DRIVE_MIN_SPEED_MPS`` (20 km/h, faster than any walk or jog), with slower
pieces shorter than ``DRIVE_BRIDGE_S`` (a junction, a traffic stop) bridged, kept
only when the whole stretch lasts ``DRIVE_MIN_SECONDS`` or longer -- so a GPS
spike or a short downhill run is never taken for a drive. Edges faster than
``DRIVE_MAX_SPEED_MPS`` are spikes and end a stretch; an edge across a recording
gap (``DRIVE_MAX_EDGE_S``) never counts. See
``docs/pipeline/197-route-story-road-privacy-and-fast-driving.md``.
"""

from __future__ import annotations

from typing import Sequence

from .metrics import RoutePoint, distance_m

DRIVE_MIN_SPEED_MPS = 20.0 / 3.6
DRIVE_MAX_SPEED_MPS = 50.0
DRIVE_MIN_SECONDS = 60.0
DRIVE_BRIDGE_S = 45.0
DRIVE_MAX_EDGE_S = 90.0


def drive_spans(segments: Sequence[Sequence[RoutePoint]]) -> list[tuple[float, float]]:
    """Every driving stretch as ``(start_time_s, end_time_s)``, in route order."""
    spans: list[tuple[float, float]] = []
    for segment in segments:
        current: tuple[float, float] | None = None
        for first, second in zip(segment, segment[1:]):
            duration = second.time_s - first.time_s
            if duration <= 0 or duration > DRIVE_MAX_EDGE_S:
                fast = None  # a gap ends any stretch
            else:
                speed = distance_m(first, second) / duration
                fast = DRIVE_MIN_SPEED_MPS <= speed <= DRIVE_MAX_SPEED_MPS
                if speed > DRIVE_MAX_SPEED_MPS:
                    fast = None
            if fast:
                if current is not None and first.time_s - current[1] <= DRIVE_BRIDGE_S:
                    current = (current[0], second.time_s)
                else:
                    if current is not None:
                        spans.append(current)
                    current = (first.time_s, second.time_s)
            elif fast is None and current is not None:
                spans.append(current)
                current = None
        if current is not None:
            spans.append(current)
    return [(start, end) for start, end in spans if end - start >= DRIVE_MIN_SECONDS]


def in_spans(start_s: float, end_s: float, spans: Sequence[tuple[float, float]]) -> bool:
    """True when the edge ``start_s..end_s`` lies inside one of ``spans``."""
    return any(lo <= start_s and end_s <= hi for lo, hi in spans)
