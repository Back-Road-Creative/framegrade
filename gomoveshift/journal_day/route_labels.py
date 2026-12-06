"""Place names for the route reel, from the day's GeoNames gazetteer (offline).

The route reel's map and its photo stops name places from the same GeoNames
country dump the journal day already reads (``--gazetteer``, e.g. ``IE.txt``,
CC BY 4.0; ``places.py``). Nothing here touches the network and nothing is
written by hand: any country's dump works, no place is hardcoded.

- **Map labels** (``map_labels``): every named feature of the kinds in
  ``FEATURE_KINDS`` -- towns and villages, peaks and hills, beaches, headlands,
  islands, bays, lakes, cliffs, waterfalls -- inside the day's track box plus
  ``MAP_MARGIN_KM``. They are written as the Route Story renderer's labels
  manifest (``layers.load_map_labels``), which picks a scale-aware handful per
  map frame. A label sits at the feature's own coordinates: it names what is on
  the map, never where the photographer stood.
- **Stop captions** (``stop_captions``): one line per photo, from where it was
  taken (its GPS, else the track position at its capture time). The nearest
  named feature within ``STOP_AT_KM`` gives ``"<feature>, <region>"``; within
  ``STOP_NEAR_KM`` ``"Near <feature>, <region>"``; else the region alone
  (``County Donegal``: the county floor). A photo with no position, or none the
  gazetteer can put in a region, refuses the reel, named -- never a guess.
"""

from __future__ import annotations

import functools
import math
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path

from . import places
from . import regions as rg

#: GeoNames feature code -> Route Story label kind (``layers._LABEL_PRIORITY``).
FEATURE_KINDS: dict[str, str] = {
    "PPLC": "city",
    "PPLA": "town",
    "PPLA2": "town",
    "PPLA3": "town",
    "PPLA4": "town",
    "PPL": "village",
    "PPLL": "village",
    "PPLX": "village",
    "MT": "peak",
    "MTS": "peak",
    "PK": "peak",
    "PKS": "peak",
    "HLL": "peak",
    "HLLS": "peak",
    "BCH": "beach",
    "BCHS": "beach",
    "CAPE": "headland",
    "PT": "headland",
    "PTS": "headland",
    "PEN": "headland",
    "ISL": "island",
    "ISLS": "island",
    "ISLET": "island",
    "BAY": "bay",
    "BAYS": "bay",
    "COVE": "bay",
    "INLT": "bay",
    "SD": "bay",
    "LK": "water",
    "LKS": "water",
    "LGN": "water",
    "CLF": "cliff",
    "FLLS": "waterfall",
    "CAVE": "cave",
    "PRK": "park",
    "FRST": "forest",
    "PASS": "gap",
}
#: How far past the track's box map labels are taken from.
MAP_MARGIN_KM = 8.0
#: A photo this close to a named feature is captioned with it outright ...
STOP_AT_KM = 0.6
#: ... this close, as "Near <feature>"; further, the region alone.
STOP_NEAR_KM = 3.0
#: A photo with no GPS takes the track point nearest its capture time, when that
#: point is no further away in time than this.
TRACK_TIME_S = 300.0


class PlaceLabelError(ValueError):
    """A place name the route reel cannot give; said before anything renders."""


@dataclass(frozen=True)
class Feature:
    name: str
    lat: float
    lon: float
    kind: str


@functools.lru_cache(maxsize=2)
def _load(path: str, mtime_ns: int, size: int) -> tuple[Feature, ...]:
    found: list[Feature] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            cols = line.rstrip("\n").split("\t")
            if len(cols) < 8:
                continue
            kind = FEATURE_KINDS.get(cols[7])
            name = cols[1].strip()
            if not kind or not name:
                continue
            try:
                lat, lon = float(cols[4]), float(cols[5])
            except ValueError:
                continue
            found.append(Feature(name, lat, lon, kind))
    return tuple(found)


def features(gazetteer: Path) -> tuple[Feature, ...]:
    """Every labelled-kind feature in the gazetteer (cached per file version)."""
    st = Path(gazetteer).stat()
    return _load(str(Path(gazetteer).resolve()), st.st_mtime_ns, st.st_size)


def _box(points, margin_km: float) -> tuple[float, float, float, float]:
    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    dlat = margin_km / 111.0
    dlon = margin_km / (111.0 * max(0.2, math.cos(math.radians(sum(lats) / len(lats)))))
    return min(lats) - dlat, min(lons) - dlon, max(lats) + dlat, max(lons) + dlon


def map_labels(gazetteer: Path, track_points, margin_km: float = MAP_MARGIN_KM) -> list[dict]:
    """The renderer's labels manifest (``layers.load_map_labels``) for the track:
    one entry per distinct name inside its box plus ``margin_km``, sorted by
    name then position so the same day always writes the same file."""
    points = [(p.lat, p.lon) for p in track_points]
    if not points:
        return []
    south, west, north, east = _box(points, margin_km)
    seen: set[str] = set()
    out: list[dict] = []
    inside = [f for f in features(gazetteer) if south <= f.lat <= north and west <= f.lon <= east]
    for f in sorted(inside, key=lambda f: (f.name.casefold(), f.lat, f.lon)):
        key = f.name.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": f.name, "latitude": f.lat, "longitude": f.lon, "kind": f.kind})
    return out


def _track_position(track_points, when) -> tuple[float, float] | None:
    best, best_s = None, TRACK_TIME_S
    for p in track_points:
        gap = abs((p.time - when).total_seconds())
        if gap <= best_s:
            best, best_s = (p.lat, p.lon), gap
    return best


def photo_position(photo, track_points) -> tuple[float, float] | None:
    """Where ``photo`` was taken: its GPS, else the track at its capture time."""
    if photo.gps:
        return tuple(photo.gps)
    if photo.taken is None or photo.offset is None:
        return None
    when = (photo.taken - photo.offset).replace(tzinfo=timezone.utc)
    return _track_position(track_points, when)


def caption_at(gazetteer: Path, point: tuple[float, float], country: str) -> str:
    """The stop caption for ``point`` (see the module docstring); "" when the
    gazetteer can put it in no region of ``country``."""
    found = places.regions_by_gps(gazetteer, [point], country)
    if not found:
        return ""
    region = rg.label(country, found[0]) or found[0]
    best, best_km = None, STOP_NEAR_KM
    for f in features(gazetteer):
        if abs(f.lat - point[0]) > 0.05 or abs(f.lon - point[1]) > 0.08:
            continue
        km = places.haversine_km(point, (f.lat, f.lon))
        if km < best_km or (km == best_km and best and f.name < best.name):
            best, best_km = f, km
    if best is None:
        return region
    if best.name.casefold() == found[0].casefold():
        return region
    lead = best.name if best_km <= STOP_AT_KM else f"Near {best.name}"
    return f"{lead}, {region}"


def stop_captions(gazetteer: Path | None, photos, track_points) -> dict[str, str]:
    """``{photo name: caption}`` for every photo; refuses, naming each, a photo
    with no position or no region."""
    if gazetteer is None:
        raise PlaceLabelError(
            "route reel place names need the GeoNames gazetteer: pass --gazetteer "
            "(e.g. IE.txt from the GeoNames export dump)"
        )
    located = {p.id: photo_position(p, track_points) for p in photos}
    country = places.country_by_gps(gazetteer, [pt for pt in located.values() if pt])
    if not country:
        raise PlaceLabelError(f"route reel place names: {gazetteer} names no country")
    captions: dict[str, str] = {}
    unknown: list[str] = []
    for p in photos:
        point = located[p.id]
        if point is None:
            unknown.append(f"{p.id} (no GPS and no track point at its capture time)")
            continue
        text = caption_at(gazetteer, point, country)
        if not text:
            unknown.append(f"{p.id} (no {country} region near {point[0]:.4f},{point[1]:.4f})")
            continue
        captions[p.id] = text
    if unknown:
        raise PlaceLabelError("route reel: no place name for " + "; ".join(unknown))
    return captions
