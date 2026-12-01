"""Offline place matching: photo GPS to the places named in the notes.

The gazetteer is a GeoNames country dump (tab-separated, e.g. ``IE.txt`` from the
``IE.zip`` file in the GeoNames export dump, CC BY 4.0), read from disk.
Nothing here touches the network. A place counts as "named in the notes" when
its name, ascii name or an alternate name of 4+ letters appears in the notes as
whole words. Each photo with GPS takes the nearest such place within
``NOTE_PLACE_KM``; failing that, nothing (it is never given a place the notes
don't name, so the AI step can't be handed a fact Joe didn't write).

``counties_by_gps`` reads the same file's admin codes to say which county each
photo was taken in (the nearest gazetteer entry within ``COUNTY_KM`` whose ADM2,
or failing that ADM1, row names a county). It is how a day whose notes name no
county or place, such as a recap day, still gets its county and a place line.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

NOTE_PLACE_KM = 4.0
MIN_NAME_LEN = 4
COUNTY_KM = 15.0
_GRID = 10  # cells per degree for the county lookup
_COUNTY_PREFIX = re.compile(r"^(county|co\.?)\s+", re.IGNORECASE)


@dataclass(frozen=True)
class Place:
    name: str
    lat: float
    lon: float


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9áéíóú' ]+", " ", text.lower().replace("’", "'"))


def places_in_notes(gazetteer: Path, notes: str) -> list[Place]:
    """Gazetteer entries whose names appear in the notes, as written there."""
    hay = f" {' '.join(_norm(notes).split())} "
    found: dict[str, Place] = {}
    with open(gazetteer, encoding="utf-8") as fh:
        for line in fh:
            cols = line.rstrip("\n").split("\t")
            if len(cols) < 6:
                continue
            try:
                lat, lon = float(cols[4]), float(cols[5])
            except ValueError:
                continue
            names = {cols[1], cols[2], *cols[3].split(",")}
            for name in names:
                name = name.strip()
                key = " ".join(_norm(name).split())
                if len(key.replace(" ", "")) < MIN_NAME_LEN:
                    continue
                if f" {key} " in hay:
                    # Keep the first entry per spelling; a name shared by two
                    # townlands keeps both, keyed apart by position.
                    found.setdefault(f"{key}@{lat:.2f},{lon:.2f}", Place(cols[1], lat, lon))
    return list(found.values())


def assign(photos, note_places: list[Place]) -> None:
    for p in photos:
        if not p.gps or not note_places:
            continue
        best = min(note_places, key=lambda pl: haversine_km(p.gps, (pl.lat, pl.lon)))
        if haversine_km(p.gps, (best.lat, best.lon)) <= NOTE_PLACE_KM:
            p.place = best.name


def _county(name: str) -> str:
    from .checks import COUNTIES

    bare = _COUNTY_PREFIX.sub("", name.strip())
    return bare if bare in COUNTIES else ""


def _county_index(gazetteer: Path) -> dict[tuple[int, int], list[tuple[float, float, str]]]:
    rows, adm1, adm2 = [], {}, {}
    with open(gazetteer, encoding="utf-8") as fh:
        for line in fh:
            cols = line.rstrip("\n").split("\t")
            if len(cols) < 12:
                continue
            try:
                lat, lon = float(cols[4]), float(cols[5])
            except ValueError:
                continue
            code, a1, a2 = cols[7], cols[10], cols[11]
            name = _county(cols[1]) or _county(cols[2])
            if code == "ADM1" and name:
                adm1[a1] = name
            elif code == "ADM2" and name:
                adm2[(a1, a2)] = name
            rows.append((lat, lon, a1, a2))
    grid: dict[tuple[int, int], list[tuple[float, float, str]]] = {}
    for lat, lon, a1, a2 in rows:
        county = adm2.get((a1, a2)) or adm1.get(a1, "")
        if county:
            cell = (math.floor(lat * _GRID), math.floor(lon * _GRID))
            grid.setdefault(cell, []).append((lat, lon, county))
    return grid


def counties_by_gps(gazetteer: Path, points) -> list[str]:
    """The counties these GPS points fall in, most points first (ties by name)."""
    points = [pt for pt in points if pt]
    if not points:
        return []
    grid = _county_index(gazetteer)
    reach = math.ceil(COUNTY_KM / 111.0 * _GRID / 0.55)  # lon degrees shrink by cos(56°)
    counts: dict[str, int] = {}
    for lat, lon in points:
        cy, cx = math.floor(lat * _GRID), math.floor(lon * _GRID)
        best, best_km = "", COUNTY_KM
        for dy in range(-reach, reach + 1):
            for dx in range(-reach, reach + 1):
                for plat, plon, county in grid.get((cy + dy, cx + dx), ()):
                    km = haversine_km((lat, lon), (plat, plon))
                    if km <= best_km:
                        best, best_km = county, km
        if best:
            counts[best] = counts.get(best, 0) + 1
    return sorted(counts, key=lambda c: (-counts[c], c))


def place_line_from(counties: list[str]) -> str:
    """``County Cork`` / ``County Cork and County Kerry`` / ``Ireland``."""
    named = [f"County {c}" for c in counties[:3]]
    if not named:
        return "Ireland"
    if len(named) == 1:
        return named[0]
    return f"{', '.join(named[:-1])} and {named[-1]}"
