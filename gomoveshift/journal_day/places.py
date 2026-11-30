"""Offline place matching: photo GPS to the places named in the notes.

The gazetteer is a GeoNames country dump (tab-separated, e.g. ``IE.txt`` from
``https://download.geonames.org/export/dump/IE.zip``, CC BY 4.0), read from disk.
Nothing here touches the network. A place counts as "named in the notes" when
its name, ascii name or an alternate name of 4+ letters appears in the notes as
whole words. Each photo with GPS takes the nearest such place within
``NOTE_PLACE_KM``; failing that, nothing (it is never given a place the notes
don't name, so the AI step can't be handed a fact Joe didn't write).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

NOTE_PLACE_KM = 4.0
MIN_NAME_LEN = 4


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
