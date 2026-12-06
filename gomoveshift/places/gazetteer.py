"""Offline gazetteer: GeoNames dump files on disk, read for localities, counties and
named features (peaks, beaches, headlands, lakes, islands, bays, towns).

The files are GeoNames export dumps (``IE.txt`` from ``IE.zip``, ``US.txt``,
``cities500.txt``; tab-separated, CC BY 4.0, GeoNames),
placed in one directory (``GMS_GAZETTEER_DIR``, default ``<cache home>/geonames``).
Nothing here touches the network, and the files' contents (hashed) are part of the
resolver's data version, so a cached answer is never reused across a data change.

Only the rows the resolver uses are kept: populated places, the admin rows that name
counties and states, and the feature codes in :data:`FEATURE_KINDS`.
"""

from __future__ import annotations

import functools
import hashlib
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Sequence

from .geo import haversine_km

#: GeoNames feature codes, by the kind a label calls them.
FEATURE_KINDS: dict[str, frozenset[str]] = {
    "peak": frozenset({"MT", "MTS", "PK", "PKS", "HLL", "HLLS", "RDGE", "SPUR", "VLC", "CRDR"}),
    "pass": frozenset({"PASS", "GAP"}),
    "beach": frozenset({"BCH", "BCHS", "STRD"}),
    "headland": frozenset({"CAPE", "PT", "PTS", "HDLD", "PEN", "PENX", "PROM", "CLF"}),
    "lake": frozenset({"LK", "LKS", "LGN", "LGNS", "RSV", "LKN", "LKO", "LKSB"}),
    "island": frozenset({"ISL", "ISLS", "ISLET", "ISLM", "ISLT", "ISLF"}),
    "bay": frozenset({"BAY", "BAYS", "COVE", "INLT", "FJD", "SD", "HBR", "ESTY"}),
    "waterfall": frozenset({"FLLS", "FLLSX"}),
    "valley": frozenset({"VAL", "VALS", "GRGE", "CNYN"}),
    "town": frozenset(
        {
            "PPL",
            "PPLA",
            "PPLA2",
            "PPLA3",
            "PPLA4",
            "PPLA5",
            "PPLC",
            "PPLG",
            "PPLL",
            "PPLS",
            "PPLF",
            "PPLR",
        }
    ),
}
_KIND_BY_CODE = {code: kind for kind, codes in FEATURE_KINDS.items() for code in codes}
#: Populated-place codes that name where someone is (never a historical or abandoned one).
_LOCALITY_CODES = FEATURE_KINDS["town"]
_GRID = 10  # cells per degree


@dataclass(frozen=True)
class GazetteerRow:
    geonameid: int
    name: str
    lat: float
    lon: float
    code: str
    cc: str
    admin1: str
    admin2: str
    population: int
    elevation_m: Optional[int]

    @property
    def kind(self) -> Optional[str]:
        return _KIND_BY_CODE.get(self.code)


@dataclass
class GazetteerIndex:
    rows: list = field(default_factory=list)
    adm1: dict = field(default_factory=dict)  # (cc, a1) -> name
    adm2: dict = field(default_factory=dict)  # (cc, a1, a2) -> name
    grid: dict = field(default_factory=dict)  # (cy, cx) -> [row index]
    version: str = ""

    def near(
        self, lat: float, lon: float, radius_km: float
    ) -> Iterable[tuple[float, GazetteerRow]]:
        """``(km, row)`` for every row within ``radius_km``, nearest first (ties by id)."""
        reach_y = math.ceil(radius_km / 111.0 * _GRID) + 1
        reach_x = (
            math.ceil(radius_km / (111.0 * max(0.05, math.cos(math.radians(lat)))) * _GRID) + 1
        )
        cy, cx = math.floor(lat * _GRID), math.floor(lon * _GRID)
        hits = []
        for dy in range(-reach_y, reach_y + 1):
            for dx in range(-reach_x, reach_x + 1):
                for i in self.grid.get((cy + dy, cx + dx), ()):
                    row = self.rows[i]
                    km = haversine_km(lat, lon, row.lat, row.lon)
                    if km <= radius_km:
                        hits.append((km, row))
        hits.sort(key=lambda h: (round(h[0], 6), h[1].geonameid))
        return hits

    def county_of(self, row: GazetteerRow) -> str:
        return self.adm2.get((row.cc, row.admin1, row.admin2), "")

    def state_of(self, row: GazetteerRow) -> str:
        return self.adm1.get((row.cc, row.admin1), "")


def _int(text: str) -> Optional[int]:
    try:
        return int(text)
    except ValueError:
        return None


def _read(paths: Sequence[Path]) -> GazetteerIndex:
    index = GazetteerIndex()
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.name.encode())
        with open(path, "rb") as raw:
            for chunk in iter(lambda: raw.read(1 << 20), b""):
                digest.update(chunk)
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                cols = line.rstrip("\n").split("\t")
                if len(cols) < 15:
                    continue
                code, cc = cols[7], cols[8].strip().upper()
                a1, a2 = cols[10], cols[11]
                if code == "ADM1":
                    index.adm1[(cc, a1)] = cols[1]
                    continue
                if code == "ADM2":
                    index.adm2[(cc, a1, a2)] = cols[1]
                    continue
                if code not in _KIND_BY_CODE:
                    continue
                try:
                    lat, lon = float(cols[4]), float(cols[5])
                    gid = int(cols[0])
                except ValueError:
                    continue
                elev = _int(cols[15]) if len(cols) > 15 and cols[15] else None
                if elev is None and len(cols) > 16 and cols[16] not in ("", "-9999"):
                    elev = _int(cols[16])
                row = GazetteerRow(
                    gid, cols[1], lat, lon, code, cc, a1, a2, _int(cols[14]) or 0, elev
                )
                cell = (math.floor(lat * _GRID), math.floor(lon * _GRID))
                index.grid.setdefault(cell, []).append(len(index.rows))
                index.rows.append(row)
    index.version = "geonames:" + digest.hexdigest()[:16] if paths else ""
    return index


@functools.lru_cache(maxsize=4)
def _cached(key: tuple) -> GazetteerIndex:
    return _read([Path(p) for p, _m, _s in key])


def gazetteer_files(directory: Optional[Path]) -> list[Path]:
    if not directory or not Path(directory).is_dir():
        return []
    return sorted(
        p for p in Path(directory).iterdir()
        if p.is_file() and p.suffix == ".txt" and not p.name.startswith(("admin", "readme"))
    )  # fmt: skip


def load_gazetteer(directory: Optional[Path]) -> Optional[GazetteerIndex]:
    """The index of every dump in ``directory``, or ``None`` when there is none. Re-read
    only when a file's size or modification time changes."""
    files = gazetteer_files(directory)
    if not files:
        return None
    key = tuple((str(p.resolve()), p.stat().st_mtime_ns, p.stat().st_size) for p in files)
    return _cached(key)
