"""Fetch one road's whole geometry from OpenStreetMap, once, for a privacy zone.

The trail film hides every point within a buffer of a road (see
``route_privacy.RoadZone`` and docs/pipeline/197). The road comes from a local
GeoJSON file that this module writes: ``gomoveshift privacy-road`` asks
Overpass for every way carrying the road's name near a town or a point, and
stores only the lines. No name goes into the file, so the file says where, not
what. Nothing here logs the road's name.

Pure functions build the query and convert the answer, so tests need no network.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Callable, Optional

DEFAULT_WITHIN_M = 15_000.0
DEFAULT_REGION_LEVEL = 4  # US state; an Irish county is 6
# Ways with one name spread wider than this are two roads, not one: refuse and
# ask for a point, never guess which.
MAX_SPREAD_M = 20_000.0
QUERY_TIMEOUT_S = 25
_M_PER_DEG = 111_320.0


class RoadGeometryError(ValueError):
    """The road could not be fetched or pinned down; the message names no road."""


def _quote(text: str) -> str:
    """An Overpass QL string literal."""
    cleaned = text.strip()
    if not cleaned:
        raise RoadGeometryError("an empty name cannot be looked up")
    return '"' + cleaned.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_road_query(
    road: str,
    *,
    near: Optional[tuple[float, float]] = None,
    town: Optional[str] = None,
    region: Optional[str] = None,
    region_level: int = DEFAULT_REGION_LEVEL,
    within_m: float = DEFAULT_WITHIN_M,
) -> str:
    """The Overpass query for every way named ``road`` near a point or a town."""
    if within_m <= 0:
        raise RoadGeometryError("the search radius must be above 0 m")
    radius = f"{within_m:.0f}"
    head = f"[out:json][timeout:{QUERY_TIMEOUT_S}];"
    way = f'way["highway"]["name"={_quote(road)}]'
    if near is not None:
        lat, lon = near
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise RoadGeometryError("the point is outside latitude/longitude range")
        return f"{head}{way}(around:{radius},{lat:.6f},{lon:.6f});out geom;"
    if not town:
        raise RoadGeometryError("give a point (--near) or a town (--town)")
    if region:
        area = f'area["name"={_quote(region)}]["admin_level"="{int(region_level)}"]->.s;'
        place = f'node["place"]["name"={_quote(town)}](area.s)->.t;'
    else:
        area = ""
        place = f'node["place"]["name"={_quote(town)}]->.t;'
    return f"{head}{area}{place}{way}(around.t:{radius});out geom;"


def _distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    mid = math.radians((a[0] + b[0]) / 2)
    dy = (a[0] - b[0]) * _M_PER_DEG
    dx = (a[1] - b[1]) * _M_PER_DEG * math.cos(mid)
    return math.hypot(dx, dy)


def road_lines(response: dict) -> list[list[tuple[float, float]]]:
    """Each way's (lat, lon) vertices, in answer order; ways without geometry are skipped."""
    lines: list[list[tuple[float, float]]] = []
    for element in response.get("elements", []):
        if element.get("type") != "way":
            continue
        points = [
            (float(p["lat"]), float(p["lon"]))
            for p in element.get("geometry") or []
            if isinstance(p, dict) and "lat" in p and "lon" in p
        ]
        if points:
            lines.append(points)
    return lines


def road_geojson(response: dict, *, max_spread_m: float = MAX_SPREAD_M) -> dict:
    """A name-free GeoJSON FeatureCollection of the road's lines.

    Refuses when no way came back, or when the ways spread wider than
    ``max_spread_m`` (two roads share the name; a point picks the right one).
    """
    lines = road_lines(response)
    if not lines:
        raise RoadGeometryError(
            "no road with that name was found there; check the spelling, the town "
            "and the region, or give a point with --near"
        )
    vertices = [p for line in lines for p in line]
    south = min(p[0] for p in vertices)
    north = max(p[0] for p in vertices)
    west = min(p[1] for p in vertices)
    east = max(p[1] for p in vertices)
    spread = _distance_m((south, west), (north, east))
    if spread > max_spread_m:
        raise RoadGeometryError(
            f"the ways found spread {spread / 1000:.0f} km apart, so more than one "
            "road has that name there; give a point on the right one with --near"
        )
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {},
                "geometry": {
                    "type": "MultiLineString",
                    "coordinates": [[[lon, lat] for lat, lon in line] for line in lines],
                },
            }
        ],
    }


def write_private(path: Path, payload: dict) -> None:
    """Write ``payload`` as JSON readable by its owner only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    os.chmod(path, 0o600)


def fetch_road(
    road: str,
    out: Path,
    *,
    post: Callable[[str], dict],
    near: Optional[tuple[float, float]] = None,
    town: Optional[str] = None,
    region: Optional[str] = None,
    region_level: int = DEFAULT_REGION_LEVEL,
    within_m: float = DEFAULT_WITHIN_M,
) -> dict:
    """Query, convert, check the file loads as a zone, write it; return counts."""
    from .route_privacy import load_road_zone

    query = build_road_query(
        road, near=near, town=town, region=region, region_level=region_level, within_m=within_m
    )
    try:
        response = post(query)
    except RuntimeError as exc:
        raise RoadGeometryError(f"OpenStreetMap could not be reached: {exc}") from exc
    payload = road_geojson(response)
    write_private(out, payload)
    load_road_zone(out)  # the file the film will read must load, or nothing ships
    lines = payload["features"][0]["geometry"]["coordinates"]
    return {"ways": len(lines), "vertices": sum(len(line) for line in lines)}
