"""Route start/end privacy trim: drop the points nearest a route's endpoints
BEFORE any downstream surface (film, dashboard, metadata) can read them.

Trimming is along-track (cumulative travelled distance in recording order),
never by wall-clock offset or point index -- a paused/slow start otherwise
leaks more of the operator's driveway than intended. Points are only ever
removed, never moved or synthesized: a segment left with fewer than two
points after trimming is dropped whole rather than kept as a single stray
fix. Wired into ``route-story-film`` (``film.py``'s ``--trim-start-m``/
``--trim-end-m``, applied right after ``select_gpx_day`` so every downstream
surface only sees the trimmed route); see
``docs/pipeline/150-route-story-route-privacy.md``.

Interior privacy zones (``PrivacyZone``/``mask_zones``) extend the same
points-only-removed, whole-segment-drop semantics to a mid-route redaction
radius rather than just the two endpoints -- see ``mask_zones`` below.
A ``RoadZone`` hides everything within a buffer of a whole road's geometry
(a GeoJSON line file, ``load_road_zone``), so a home can be kept off the map
by naming its road instead of its address; see
``docs/pipeline/197-route-story-road-privacy-and-fast-driving.md``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from math import ceil, cos, radians, sqrt
from pathlib import Path
from typing import Protocol, Sequence

from .metrics import RoutePoint, distance_m

#: A road zone's buffer when none is given: everything within 1 km of the road.
DEFAULT_ROAD_BUFFER_M = 1000.0
# An edge between two kept fixes is checked every this many metres for a zone.
EDGE_SAMPLE_M = 10.0
#: Metres per degree of latitude (and of longitude at the equator).
_M_PER_DEG = 111_320.0


class RouteTrimError(ValueError):
    """Raised when a requested trim would remove the entire route."""


@dataclass(frozen=True)
class RouteTrim:
    """Requested along-track privacy trim, in meters from each endpoint."""

    start_m: float = 0.0
    end_m: float = 0.0


@dataclass(frozen=True)
class TrimResult:
    """Outcome of applying a ``RouteTrim`` to a route's segments.

    ``removed_start_m``/``removed_end_m`` are the ACTUAL along-track distance
    dropped from each end -- point granularity means this is always >= the
    requested ``trim.start_m``/``trim.end_m``, never less.
    """

    segments: list[list[RoutePoint]]
    removed_start_points: int
    removed_end_points: int
    removed_start_m: float
    removed_end_m: float
    trim: RouteTrim


def trim_route(segments: Sequence[Sequence[RoutePoint]], trim: RouteTrim) -> TrimResult:
    """Drop points within ``trim.start_m``/``trim.end_m`` of the route's ends.

    Distance accumulates only across edges actually measured within a
    segment -- a gap between segments carries the running total forward
    without adding distance for the unobserved crossing, so a short segment
    entirely inside the trim radius is dropped whole rather than anchoring a
    phantom edge.
    """
    if trim.start_m == 0.0 and trim.end_m == 0.0:
        return TrimResult(
            segments=segments,
            removed_start_points=0,
            removed_end_points=0,
            removed_start_m=0.0,
            removed_end_m=0.0,
            trim=trim,
        )

    flat: list[tuple[int, RoutePoint]] = []
    cumulative: list[float] = []
    running = 0.0
    previous_point: RoutePoint | None = None
    previous_segment_index: int | None = None
    for segment_index, segment in enumerate(segments):
        for point in segment:
            if previous_point is not None and previous_segment_index == segment_index:
                running += distance_m(previous_point, point)
            flat.append((segment_index, point))
            cumulative.append(running)
            previous_point = point
            previous_segment_index = segment_index

    total_length_m = cumulative[-1] if cumulative else 0.0

    def _over_trim() -> RouteTrimError:
        return RouteTrimError(
            f"route trim of start_m={trim.start_m} end_m={trim.end_m} would remove "
            f"the entire route; route length is {total_length_m:.1f} m"
        )

    if not flat:
        raise _over_trim()

    keep_start_threshold = trim.start_m
    keep_end_threshold = total_length_m - trim.end_m

    kept_by_segment: dict[int, list[int]] = {}
    for index, (segment_index, _point) in enumerate(flat):
        distance = cumulative[index]
        if distance < keep_start_threshold or distance > keep_end_threshold:
            continue
        kept_by_segment.setdefault(segment_index, []).append(index)

    result_segments: list[list[RoutePoint]] = []
    kept_indices: list[int] = []
    for segment_index in sorted(kept_by_segment):
        indices = kept_by_segment[segment_index]
        if len(indices) < 2:
            continue
        result_segments.append([flat[index][1] for index in indices])
        kept_indices.extend(indices)

    if not result_segments:
        raise _over_trim()

    first_index = kept_indices[0]
    last_index = kept_indices[-1]
    return TrimResult(
        segments=result_segments,
        removed_start_points=first_index,
        removed_end_points=len(flat) - 1 - last_index,
        removed_start_m=cumulative[first_index],
        removed_end_m=total_length_m - cumulative[last_index],
        trim=trim,
    )


def receipt_fragment(result: TrimResult, zone_result: "ZoneMaskResult | None" = None) -> dict:
    """The ``film_receipt`` fragment attached for this trim.

    ``zone_result``, when supplied, adds a ``zones`` block carrying only
    counts and removed points/metres -- never the requested zone centers or
    radii -- so a public receipt (which copies ``route_trim`` verbatim, see
    ``public_receipt.py``) can never leak a zone's location.
    """
    fragment = {
        "route_trim": {
            "start_m": result.trim.start_m,
            "end_m": result.trim.end_m,
            "removed_start_points": result.removed_start_points,
            "removed_end_points": result.removed_end_points,
            "removed_start_m": result.removed_start_m,
            "removed_end_m": result.removed_end_m,
        }
    }
    if zone_result is not None:
        fragment["route_trim"]["zones"] = {
            "count": zone_result.zone_count,
            "removed_points": zone_result.removed_points,
            "removed_m": zone_result.removed_m,
        }
    return fragment


@dataclass(frozen=True)
class PrivacyZone:
    """A requested interior privacy zone, in meters.

    Everything within ``radius_m`` of (``center_lat``, ``center_lon``) is
    masked out of the route by :func:`mask_zones`.
    """

    center_lat: float
    center_lon: float
    radius_m: float

    def __post_init__(self) -> None:
        # A swapped LAT,LON or a zero radius would otherwise mask nothing, silently.
        if not -90.0 <= self.center_lat <= 90.0:
            raise ValueError(f"privacy zone latitude {self.center_lat} is outside -90..90")
        if not -180.0 <= self.center_lon <= 180.0:
            raise ValueError(f"privacy zone longitude {self.center_lon} is outside -180..180")
        if not self.radius_m > 0:
            raise ValueError(f"privacy zone radius must be > 0 m, got {self.radius_m}")

    def contains(self, latitude: float, longitude: float, margin_m: float = 0.0) -> bool:
        return (
            distance_m(
                RoutePoint(0.0, self.center_lat, self.center_lon),
                RoutePoint(0.0, latitude, longitude),
            )
            <= self.radius_m + margin_m
        )


class _Zone(Protocol):
    def contains(self, latitude: float, longitude: float, margin_m: float = 0.0) -> bool: ...


def _segment_distance_m(
    lat: float, lon: float, a: tuple[float, float], b: tuple[float, float]
) -> float:
    """Metres from (lat, lon) to the line piece a-b, on a local flat projection
    centred on the point (exact enough over a road's few-km pieces)."""
    scale = _M_PER_DEG * cos(radians(lat))
    ax, ay = (a[1] - lon) * scale, (a[0] - lat) * _M_PER_DEG
    bx, by = (b[1] - lon) * scale, (b[0] - lat) * _M_PER_DEG
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    t = 0.0 if length2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / length2))
    px, py = ax + t * dx, ay + t * dy
    return sqrt(px * px + py * py)


@dataclass(frozen=True)
class RoadZone:
    """Everything within ``buffer_m`` of any of ``lines`` (each a run of
    ``(lat, lon)`` vertices along a road) -- side roads and driveways off the
    road inside the buffer included. Carries no name: a receipt or log never
    learns which road it is."""

    lines: tuple[tuple[tuple[float, float], ...], ...]
    buffer_m: float = DEFAULT_ROAD_BUFFER_M

    def __post_init__(self) -> None:
        if not self.buffer_m > 0:
            raise ValueError(f"road zone buffer must be > 0 m, got {self.buffer_m}")
        if not any(len(line) >= 1 for line in self.lines):
            raise ValueError("road zone has no road geometry")
        for line in self.lines:
            for lat, lon in line:
                if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                    raise ValueError(f"road zone vertex {lat},{lon} is out of range")
        south = min(lat for line in self.lines for lat, _ in line)
        north = max(lat for line in self.lines for lat, _ in line)
        west = min(lon for line in self.lines for _, lon in line)
        east = max(lon for line in self.lines for _, lon in line)
        object.__setattr__(self, "_box", (south, north, west, east))

    def contains(self, latitude: float, longitude: float, margin_m: float = 0.0) -> bool:
        reach = self.buffer_m + margin_m
        south, north, west, east = self._box  # type: ignore[attr-defined]
        lat_pad = reach / _M_PER_DEG
        lon_pad = reach / (_M_PER_DEG * max(0.01, cos(radians(latitude))))
        if not (
            south - lat_pad <= latitude <= north + lat_pad
            and west - lon_pad <= longitude <= east + lon_pad
        ):
            return False
        for line in self.lines:
            if len(line) == 1:
                if _segment_distance_m(latitude, longitude, line[0], line[0]) <= reach:
                    return True
                continue
            for a, b in zip(line, line[1:]):
                if _segment_distance_m(latitude, longitude, a, b) <= reach:
                    return True
        return False


def _geojson_lines(node) -> list[list[tuple[float, float]]]:
    if not isinstance(node, dict):
        raise ValueError("not a GeoJSON object")
    kind = node.get("type")
    if kind == "FeatureCollection":
        return [line for feature in node.get("features") or [] for line in _geojson_lines(feature)]
    if kind == "Feature":
        return _geojson_lines(node.get("geometry") or {})
    if kind == "GeometryCollection":
        return [line for geom in node.get("geometries") or [] for line in _geojson_lines(geom)]
    coords = node.get("coordinates")
    runs = {
        "LineString": lambda c: [c],
        "MultiLineString": lambda c: c,
        "Polygon": lambda c: c,
        "MultiPolygon": lambda c: [ring for poly in c for ring in poly],
        "Point": lambda c: [[c]],
        "MultiPoint": lambda c: [c],
    }.get(kind)
    if runs is None or coords is None:
        raise ValueError(f"unsupported GeoJSON geometry {kind!r}")
    # GeoJSON is lon,lat; a zone works in lat,lon.
    return [[(float(v[1]), float(v[0])) for v in run] for run in runs(coords)]


def load_road_zone(path: Path, buffer_m: float = DEFAULT_ROAD_BUFFER_M) -> RoadZone:
    """A :class:`RoadZone` from a GeoJSON file of the road's lines (as
    ``gomoveshift privacy-road`` writes it). Raises ``ValueError`` naming the
    file -- never its contents -- when it is missing, unreadable or empty."""
    try:
        data = json.loads(Path(path).read_text("utf-8"))
        lines = [line for line in _geojson_lines(data) if line]
    except (OSError, ValueError, TypeError, IndexError, KeyError) as exc:
        raise ValueError(f"privacy road file {path}: {exc}") from None
    if not lines:
        raise ValueError(f"privacy road file {path}: no road geometry")
    try:
        return RoadZone(tuple(tuple(line) for line in lines), float(buffer_m))
    except ValueError as exc:
        raise ValueError(f"privacy road file {path}: {exc}") from None


def parse_road_spec(text: str) -> tuple[Path, float]:
    """``FILE`` or ``FILE,BUFFER_M`` -> ``(path, buffer_m)`` (default
    ``DEFAULT_ROAD_BUFFER_M``)."""
    raw = str(text).strip()
    path, _, buffer = raw.rpartition(",")
    if not path:
        return Path(raw), DEFAULT_ROAD_BUFFER_M
    try:
        value = float(buffer)
    except ValueError:
        return Path(raw), DEFAULT_ROAD_BUFFER_M  # a comma in the file name
    if not value > 0:
        raise ValueError(f"privacy road {raw!r}: buffer must be > 0 m")
    return Path(path), value


def inside_zones(
    latitude: float, longitude: float, zones: Sequence[_Zone], margin_m: float = 0.0
) -> bool:
    """True when (latitude, longitude) is inside any of ``zones`` (+ ``margin_m``)."""
    return any(zone.contains(latitude, longitude, margin_m) for zone in zones)


@dataclass(frozen=True)
class ZoneMaskResult:
    """Outcome of applying one or more ``PrivacyZone``s to a route's segments.

    ``removed_points`` is every input point absent from ``segments`` --
    masked-by-radius points and any leftover single-point run too short to
    keep, same whole-segment-drop rule as ``trim_route``. Overlapping zones
    never double-count a point. ``removed_m`` is the along-track span
    actually covered by radius-masked points (the "hole" a zone or union of
    zones cut into the route).
    """

    segments: list[list[RoutePoint]]
    removed_points: int
    removed_m: float
    zone_count: int


def mask_zones(
    segments: Sequence[Sequence[RoutePoint]],
    zones: Sequence[_Zone],
    *,
    margin_m: float = 0.0,
) -> ZoneMaskResult:
    """Drop every point within any zone in ``zones`` (``PrivacyZone`` or
    ``RoadZone``), widened by ``margin_m`` -- the film passes its display
    smoothing's largest shift, so a smoothed line can never be drawn back
    inside a zone.

    Unlike ``trim_route`` (which only ever removes a prefix/suffix), a zone
    sits in the middle of a segment: a segment a zone splits yields two kept
    segments with a real gap between them -- the removed hole is never
    bridged into a single, falsely-continuous segment. A run of kept points
    left with fewer than two points (whether because a zone masked its
    neighbours down to a stray fix, or an entire short segment sits inside a
    zone) is dropped whole, same as ``trim_route``. A route left entirely
    masked (zero kept segments) raises ``RouteTrimError``, with the route's
    actual along-track length in the message -- the same error family
    ``trim_route`` raises on over-trim.
    """
    if not zones:
        return ZoneMaskResult(segments=segments, removed_points=0, removed_m=0.0, zone_count=0)

    def _masked(point: RoutePoint) -> bool:
        return inside_zones(point.latitude, point.longitude, zones, margin_m)

    def _edge_crosses(first: RoutePoint, second: RoutePoint) -> bool:
        # Two kept fixes either side of a zone (sparse GPS, a fast drive): the
        # straight line drawn between them would cross it, so the line breaks.
        steps = ceil(distance_m(first, second) / EDGE_SAMPLE_M)
        return any(
            inside_zones(
                first.latitude + (second.latitude - first.latitude) * k / steps,
                first.longitude + (second.longitude - first.longitude) * k / steps,
                zones,
                margin_m,
            )
            for k in range(1, steps)
        )

    total_points = 0
    total_length_m = 0.0
    kept_points = 0
    removed_m = 0.0
    result_segments: list[list[RoutePoint]] = []

    for segment in segments:
        if not segment:
            continue
        total_points += len(segment)
        cumulative = [0.0] * len(segment)
        running = 0.0
        for index in range(1, len(segment)):
            running += distance_m(segment[index - 1], segment[index])
            cumulative[index] = running
        total_length_m += running

        masked = [_masked(point) for point in segment]

        run_start: int | None = None
        for index, is_masked in enumerate(masked):
            if is_masked and run_start is None:
                run_start = index
            elif not is_masked and run_start is not None:
                removed_m += cumulative[index - 1] - cumulative[run_start]
                run_start = None
        if run_start is not None:
            removed_m += cumulative[-1] - cumulative[run_start]

        run: list[RoutePoint] = []
        for point, is_masked in zip(segment, masked):
            if is_masked:
                if len(run) >= 2:
                    result_segments.append(run)
                    kept_points += len(run)
                run = []
                continue
            if run and _edge_crosses(run[-1], point):
                if len(run) >= 2:
                    result_segments.append(run)
                    kept_points += len(run)
                run = []
            run.append(point)
        if len(run) >= 2:
            result_segments.append(run)
            kept_points += len(run)

    if not result_segments:
        raise RouteTrimError(
            f"privacy zones ({len(zones)}) would remove the entire route; "
            f"route length is {total_length_m:.1f} m"
        )

    return ZoneMaskResult(
        segments=result_segments,
        removed_points=total_points - kept_points,
        removed_m=removed_m,
        zone_count=len(zones),
    )
