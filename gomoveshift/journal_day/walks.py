"""Walks in the day's GPX track, each described in one fixed sentence (no model).

The track is cut into steps (one point to the next). A step is on foot when its
speed is between ``FOOT_MIN_KMH`` and ``FOOT_MAX_KMH``, a stop below that, a
drive above it, and a gap when the two points are more than ``GAP_BREAK_S`` apart
(GPS lost, or the logger off). A walk is a run of on-foot steps; stops inside it
are merged in while each pause lasts no longer than ``PAUSE_MERGE_S``; a drive or a
gap ends it, and stops at either end are trimmed. A run counts as a walk only when
it lasts ``MIN_WALK_S``, covers ``MIN_WALK_M`` and reaches ``MIN_WALK_REACH_M``
from its start (a short stop at a viewpoint is
not a walk).

Each walk gets: its start and end time, duration, distance (the sum of the
point-to-point great-circle distances), its 8-point compass direction (start to
the farthest point when the walk came back near its start, else start to end), its
shape (``out and back``, ``loop`` or ``one way``), and the photos taken during it.
The start place is named by the caller with the same rules as the photos (a place
the notes name within 4 km of the start, else the county). The sentence is a fixed
template filled with rounded numbers (``DISTANCE_*`` and ``DURATION_STEP_MIN``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .places import haversine_km

FOOT_MIN_KMH = 0.5  # slower than this between two points: a stop
FOOT_MAX_KMH = 7.0  # faster than this: a drive (or a bike)
MIN_WALK_S = 600  # a walk lasts at least 10 minutes ...
MIN_WALK_M = 300  # ... and covers at least 300 m
#: ... and gets at least this far from where it began: GPS wander while parked can
#: add up to a walk's distance without ever leaving the car park.
MIN_WALK_REACH_M = 150
PAUSE_MERGE_S = 300  # a pause of up to 5 minutes inside a walk is part of it
GAP_BREAK_S = 600  # points farther apart than this: a GPS gap, which ends a walk
#: Back within this share of the farthest distance (or ``RETURN_NEAR_MIN_M``) of the
#: start: the walk came back.
RETURN_NEAR_SHARE = 0.2
RETURN_NEAR_MIN_M = 100
#: A walk that came back is a loop when its way back runs on average farther than
#: this share of the farthest distance (or ``LOOP_SEPARATION_MIN_M``) from its way
#: out; otherwise it is out and back.
LOOP_SEPARATION_SHARE = 0.2
LOOP_SEPARATION_MIN_M = 75
DISTANCE_SMALL_STEP_M = 50  # under 1 km: to the nearest 50 m
DISTANCE_STEP_KM = 0.1  # from 1 km: to the nearest 0.1 km
DURATION_STEP_MIN = 5  # to the nearest 5 minutes, at least 5

OUT_AND_BACK = "out and back"
LOOP = "loop"
ONE_WAY = "one way"
COMPASS = ("north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest")

FOOT, STOP, DRIVE, GAP = "foot", "stop", "drive", "gap"


@dataclass
class Walk:
    start: object  # TrackPoint
    end: object
    points: list
    distance_m: float
    direction: str
    shape: str
    photos: list[str] = field(default_factory=list)
    place: str = ""  # filled by the caller (``build``)
    place_is_county: bool = True

    @property
    def duration_s(self) -> float:
        return (self.end.time - self.start.time).total_seconds()

    def sentence(self) -> str:
        return sentence(self)

    def as_dict(self, zone=None) -> dict:
        def when(t):
            return (t.astimezone(zone) if zone else t).isoformat()

        return {
            "start": when(self.start.time),
            "end": when(self.end.time),
            "start_point": [self.start.lat, self.start.lon],
            "end_point": [self.end.lat, self.end.lon],
            "duration_min": round(self.duration_s / 60, 1),
            "distance_km": round(self.distance_m / 1000, 3),
            "direction": self.direction,
            "shape": self.shape,
            "place": self.place,
            "place_is_county": self.place_is_county,
            "photos": list(self.photos),
            "sentence": self.sentence(),
        }


def _m(a, b) -> float:
    return haversine_km((a.lat, a.lon), (b.lat, b.lon)) * 1000.0


def step_kind(a, b) -> str:
    dt = (b.time - a.time).total_seconds()
    if dt <= 0:
        return STOP
    if dt > GAP_BREAK_S:
        return GAP
    kmh = _m(a, b) / dt * 3.6
    if kmh < FOOT_MIN_KMH:
        return STOP
    if kmh > FOOT_MAX_KMH:
        return DRIVE
    return FOOT


def bearing_deg(a, b) -> float:
    lat1, lat2 = math.radians(a.lat), math.radians(b.lat)
    dlon = math.radians(b.lon - a.lon)
    x = math.sin(dlon) * math.cos(lat2)
    y = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    return math.degrees(math.atan2(x, y)) % 360.0


def compass(deg: float) -> str:
    return COMPASS[int((deg + 22.5) // 45) % 8]


def _to_segment_m(p, a, b) -> float:
    """Metres from ``p`` to the segment ``a``-``b`` (flat earth: walks are short)."""
    k = math.cos(math.radians(p.lat)) * 111_320.0
    ax, ay = (a.lon - p.lon) * k, (a.lat - p.lat) * 110_540.0
    bx, by = (b.lon - p.lon) * k, (b.lat - p.lat) * 110_540.0
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / length))
    return math.hypot(ax + t * dx, ay + t * dy)


def _shape(points) -> tuple[str, object]:
    """``(shape, the point the direction is taken to)``."""
    start = points[0]
    far_i = max(range(len(points)), key=lambda i: _m(start, points[i]))
    far_m = _m(start, points[far_i])
    if _m(start, points[-1]) > max(RETURN_NEAR_MIN_M, RETURN_NEAR_SHARE * far_m):
        return ONE_WAY, points[-1]
    out, back = points[: far_i + 1], points[far_i:]
    if len(out) < 2 or len(back) < 2:
        return OUT_AND_BACK, points[far_i]
    apart = [min(_to_segment_m(p, a, b) for a, b in zip(out, out[1:])) for p in back]
    mean = sum(apart) / len(apart)
    if mean > max(LOOP_SEPARATION_MIN_M, LOOP_SEPARATION_SHARE * far_m):
        return LOOP, points[far_i]
    return OUT_AND_BACK, points[far_i]


def _walk(points) -> Walk | None:
    if len(points) < 2:
        return None
    distance = sum(_m(a, b) for a, b in zip(points, points[1:]))
    duration = (points[-1].time - points[0].time).total_seconds()
    if duration < MIN_WALK_S or distance < MIN_WALK_M:
        return None
    if max(_m(points[0], p) for p in points) < MIN_WALK_REACH_M:
        return None
    shape, toward = _shape(points)
    direction = compass(bearing_deg(points[0], toward)) if _m(points[0], toward) > 0 else ""
    return Walk(points[0], points[-1], list(points), distance, direction, shape)


def find_walks(track) -> list[Walk]:
    """The walks in ``track`` (a ``track.Track``), in time order."""
    pts = list(track.points)
    walks: list[Walk] = []
    run: list[int] = []  # indexes of the points in the current walk
    pause: list[int] = []  # stop steps waiting to be merged in
    pause_s = 0.0

    def close():
        nonlocal run, pause, pause_s
        if run:
            walk = _walk([pts[i] for i in run])
            if walk is not None:
                walks.append(walk)
        run, pause, pause_s = [], [], 0.0

    for i in range(len(pts) - 1):
        kind = step_kind(pts[i], pts[i + 1])
        if kind == FOOT:
            if not run:
                run = [i]
            run += pause + [i + 1]
            pause, pause_s = [], 0.0
        elif kind == STOP and run:
            pause.append(i + 1)
            pause_s += (pts[i + 1].time - pts[i].time).total_seconds()
            if pause_s > PAUSE_MERGE_S:
                close()
        else:
            close()
    close()
    return walks


def attach_photos(walks: list[Walk], utc_by_photo: dict) -> None:
    """Each photo taken between a walk's start and end (its UTC capture time) joins
    that walk, in time order."""
    for walk in walks:
        walk.photos = [
            pid
            for pid, t in sorted(utc_by_photo.items(), key=lambda kv: (kv[1], kv[0]))
            if walk.start.time <= t <= walk.end.time
        ]


def distance_text(metres: float) -> str:
    if metres < 1000 - DISTANCE_SMALL_STEP_M / 2:
        step = DISTANCE_SMALL_STEP_M
        return f"{max(step, int(round(metres / step)) * step)} m"
    km = round(round(metres / 1000 / DISTANCE_STEP_KM) * DISTANCE_STEP_KM, 1)
    return f"{km:g} km"


def duration_text(seconds: float) -> str:
    minutes = max(
        DURATION_STEP_MIN, int(round(seconds / 60 / DURATION_STEP_MIN)) * DURATION_STEP_MIN
    )
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{rest} minutes"
    text = "1 hour" if hours == 1 else f"{hours} hours"
    return f"{text} {rest} minutes" if rest else text


def sentence(walk: Walk) -> str:
    """The walk in one fixed-template sentence."""
    where = f"in {walk.place}" if walk.place_is_county else walk.place
    distance, duration = distance_text(walk.distance_m), duration_text(walk.duration_s)
    if not walk.place:
        where = ""
    if walk.shape == LOOP:
        at = f" {where if walk.place_is_county else 'from ' + where}" if where else ""
        return f"Walked a loop of about {distance}{at}, about {duration}."
    if walk.shape == OUT_AND_BACK:
        at = f" {where if walk.place_is_county else 'along ' + where}" if where else ""
        return f"Walked about {distance} {walk.direction}{at}, about {duration}, out and back."
    at = f" {where if walk.place_is_county else 'from ' + where}" if where else ""
    return f"Walked about {distance} {walk.direction}{at}, about {duration}."
