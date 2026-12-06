"""Official county polygons as a point lookup: the resolver's authoritative county source.

The polygons are the ones the retained-route boundary proof already pins and verifies
(:mod:`gomoveshift.pipeline.boundary_proof`): Census TIGER 2026 counties for the USA and
Tailte Eireann's 2026 statutory county map for Ireland. Both are public (TIGER: US
Government work, public domain; Tailte: CC BY 4.0, (c) Tailte Eireann) and are checked
against their published SHA-256 before use.

The resolver reads them only once they are on disk (``cached_only``): it never starts a
download itself, so a lookup never waits on, or fails with, a remote service. The drive's
boundary proof fetches them the first time it needs them.

A point inside a polygon resolves to that county. A point just outside every polygon
(a cliff edge, a pier, GPS error at the shore) resolves to the nearest county within the
set's margin. Beyond the margin the set says "outside" and names the nearest county, so
the resolver can tell open sea from a country the set does not cover.
"""

from __future__ import annotations

import io
import logging
import struct
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence

from shapely import STRtree
from shapely.geometry import Point

logger = logging.getLogger(__name__)

Projector = Callable[[float, float], tuple[float, float]]


@dataclass(frozen=True)
class BoundaryRegion:
    county: str
    state: Optional[str]
    country: str
    country_code: str


@dataclass(frozen=True)
class BoundaryHit:
    region: BoundaryRegion
    #: 0.0 inside the polygon, else the distance to it in the set's units.
    distance: float
    inside: bool
    within_margin: bool


class RegionSet:
    """One official boundary set, in one projection.

    ``regions`` pairs each :class:`BoundaryRegion` with its geometry in ``project``'s
    coordinates; ``margin`` is in the same units. ``bounds`` (lat/lon box) is where the
    set claims to know the counties at all.
    """

    def __init__(
        self,
        *,
        name: str,
        version: str,
        regions: Sequence[tuple[BoundaryRegion, object]],
        project: Projector,
        margin: float,
        bounds: tuple[float, float, float, float],
    ):
        self.name = name
        self.version = version
        self.project = project
        self.margin = float(margin)
        self.bounds = bounds  # (south, west, north, east)
        # A stable order, so two equally near regions always resolve the same way.
        ordered = sorted(regions, key=lambda rg: (rg[0].county, rg[0].state or ""))
        self._regions = [r for r, _ in ordered]
        self._geoms = [g for _, g in ordered]
        self._tree = STRtree(self._geoms) if self._geoms else None

    def counties(self) -> frozenset[str]:
        return frozenset(r.county for r in self._regions)

    def in_bounds(self, lat: float, lon: float) -> bool:
        s, w, n, e = self.bounds
        return s <= lat <= n and w <= lon <= e

    def _candidates(self, point: Point, reach: float) -> list[int]:
        if self._tree is None:
            return []
        return sorted(int(i) for i in self._tree.query(point.buffer(reach)))

    def lookup(self, lat: float, lon: float, *, search: float = 0.0) -> Optional[BoundaryHit]:
        """The region holding ``lat, lon``; else the nearest within ``max(margin, search)``
        (``within_margin`` says whether it is inside the margin); else ``None``."""
        point = Point(*self.project(lat, lon))
        reach = max(self.margin, search)
        best: Optional[tuple[float, int]] = None
        for i in self._candidates(point, reach):
            geom = self._geoms[i]
            if geom.covers(point):  # type: ignore[attr-defined]
                return BoundaryHit(self._regions[i], 0.0, True, True)
            d = float(geom.distance(point))  # type: ignore[attr-defined]
            if d <= reach and (best is None or d < best[0]):
                best = (d, i)
        if best is None:
            return None
        return BoundaryHit(self._regions[best[1]], best[0], False, best[0] <= self.margin)


class LazyShapefileRegionSet(RegionSet):
    """A Census county shapefile, indexed by each record's bounding box and parsed only
    for the records a lookup touches (the national file holds millions of vertices)."""

    def __init__(
        self,
        *,
        name: str,
        version: str,
        shp: bytes,
        shx: bytes,
        rows: Sequence[tuple[int, BoundaryRegion]],
        margin: float,
        bounds: tuple[float, float, float, float],
        parse: Callable[[bytes, bytes, int], object],
    ):
        super().__init__(
            name=name, version=version, regions=(), project=lambda la, lo: (lo, la),
            margin=margin, bounds=bounds,
        )  # fmt: skip
        self._shp, self._shx, self._parse = shp, shx, parse
        self._rows = sorted(rows, key=lambda r: (r[1].county, r[1].state or "", r[0]))
        self._bbox = [_record_bbox(shp, shx, row) for row, _ in self._rows]
        self._parsed: dict[int, object] = {}

    def counties(self) -> frozenset[str]:
        return frozenset(r.county for _, r in self._rows)

    def lookup(self, lat: float, lon: float, *, search: float = 0.0) -> Optional[BoundaryHit]:
        reach = max(self.margin, search)
        point = Point(lon, lat)
        best: Optional[tuple[float, int]] = None
        for i, box in enumerate(self._bbox):
            if box is None:
                continue
            xmin, ymin, xmax, ymax = box
            if not (xmin - reach <= lon <= xmax + reach and ymin - reach <= lat <= ymax + reach):
                continue
            geom = self._parsed.get(i)
            if geom is None:
                try:
                    geom = self._parse(self._shp, self._shx, self._rows[i][0])
                except Exception as exc:  # noqa: BLE001 -- one bad record never hides the rest
                    logger.warning("boundary record %s unreadable: %s", self._rows[i][1], exc)
                    self._bbox[i] = None
                    continue
                self._parsed[i] = geom
            if geom.covers(point):  # type: ignore[attr-defined]
                return BoundaryHit(self._rows[i][1], 0.0, True, True)
            d = float(geom.distance(point))  # type: ignore[attr-defined]
            if d <= reach and (best is None or d < best[0]):
                best = (d, i)
        if best is None:
            return None
        return BoundaryHit(self._rows[best[1]][1], best[0], False, best[0] <= self.margin)


def _record_bbox(shp: bytes, shx: bytes, row: int) -> Optional[tuple[float, float, float, float]]:
    try:
        offset_words, _length = struct.unpack_from(">II", shx, 100 + 8 * row)
        pos = offset_words * 2 + 8
        if struct.unpack_from("<I", shp, pos)[0] != 5:
            return None
        return struct.unpack_from("<4d", shp, pos + 4)
    except struct.error:
        return None


# --- builders from the boundary proof's pinned, cached archives -------------------------

#: Ireland's statutory county map is the Republic only; Northern Ireland lies inside its
#: box but outside its polygons, so "outside" there never means open sea (see resolver).
_IE_BOUNDS = (51.2, -11.0, 55.6, -5.3)
#: The 50 states, DC and the territories' extent, loosely.
_US_BOUNDS = (-15.0, -180.0, 72.0, -64.0)
#: Shore margin, metres (ITM) for Ireland: the boundary proof's own ``IE_MARGIN_M``.
#: Degrees for the TIGER set (about 330 m north-south, 250 m east-west at 40 N).
_US_MARGIN_DEG = 0.003


def _ie_county_name(key: str) -> str:
    words = " ".join(w[:1].upper() + w[1:] for w in key.split())
    return words if words.lower().startswith(("county ", "city ")) else f"County {words}"


def ireland_region_set(prover, *, cached_only: bool = True) -> Optional[RegionSet]:
    """Tailte's 2026 statutory counties as a :class:`RegionSet`, or ``None`` when the map is
    not cached (``cached_only``) or cannot be read."""
    from gomoveshift.pipeline import boundary_proof as bp  # noqa: PLC0415

    filename, sha = prover.ie_source
    if cached_only and not (Path(prover.cache_dir) / filename).is_file():
        return None
    try:
        parts = prover._ie_parts()
    except Exception as exc:  # noqa: BLE001 -- a missing map is "not covered", never a crash
        logger.info("place resolver: Tailte county map unavailable: %s", exc)
        return None
    regions = [
        (BoundaryRegion(_ie_county_name(key), None, "Ireland", "IE"), part)
        for key, polys in parts.items()
        for part in polys
    ]
    return RegionSet(
        name="tailte2026-counties",
        version=f"{filename}:{sha[:16]}",
        regions=regions,
        project=bp.itm,
        margin=bp.IE_MARGIN_M,
        bounds=_IE_BOUNDS,
    )


def _state_names() -> dict[str, str]:
    from gomoveshift.pipeline.boundary_proof import _state_fips  # noqa: PLC0415
    from gomoveshift.pipeline.geo_constants import US_STATE_ABBREVS  # noqa: PLC0415

    out: dict[str, str] = {}
    for name in US_STATE_ABBREVS:
        fips = _state_fips(name)
        if fips:
            out[fips] = name
    return out


def us_region_set(prover, *, cached_only: bool = True) -> Optional[RegionSet]:
    """TIGER 2026 counties (and county equivalents: parishes, boroughs, independent
    cities) as a lazily parsed :class:`RegionSet`, or ``None`` when not cached."""
    from gomoveshift.pipeline import boundary_proof as bp  # noqa: PLC0415

    filename, sha = prover.sources["county"]
    if cached_only and not (Path(prover.cache_dir) / filename).is_file():
        return None
    try:
        data = prover._pinned_zip("county")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            by_ext = {Path(n).suffix: n for n in z.namelist()}
            dbf, shp, shx = (z.read(by_ext[e]) for e in (".dbf", ".shp", ".shx"))
        states = _state_names()
        rows = []
        for index, values in bp._dbf_rows(dbf):
            state = states.get(values.get("STATEFP", ""))
            name = values.get("NAMELSAD") or values.get("NAME") or ""
            if state and name:
                rows.append((index, BoundaryRegion(name, state, "United States", "US")))
    except Exception as exc:  # noqa: BLE001 -- a missing archive is "not covered"
        logger.info("place resolver: TIGER county archive unavailable: %s", exc)
        return None
    return LazyShapefileRegionSet(
        name="tiger2026-counties",
        version=f"{filename}:{sha[:16]}",
        shp=shp,
        shx=shx,
        rows=rows,
        margin=_US_MARGIN_DEG,
        bounds=_US_BOUNDS,
        parse=bp._polygon_from_shp,
    )


def default_region_sets(cache_dir: Optional[Path] = None) -> list[RegionSet]:
    """Every official set already on disk, in a fixed order."""
    from gomoveshift.pipeline.boundary_proof import CensusBoundaryProver  # noqa: PLC0415

    prover = CensusBoundaryProver(cache_dir)
    found: Iterable[Optional[RegionSet]] = (ireland_region_set(prover), us_region_set(prover))
    return [s for s in found if s is not None]
