"""The one place resolver: GPS point(s) to a county-or-finer label, plus the named
features near a route (peaks, beaches, headlands, lakes, islands, bays, towns).

Sources, asked in a fixed order, so the same point and the same data always give the
same answer (no model, no vote that can tie differently):

1. Official county polygons already on disk (:mod:`.boundaries`): Census TIGER 2026
   for the USA, Tailte Eireann 2026 for Ireland. Exact containment, offline.
2. The offline gazetteer (:mod:`.gazetteer`, GeoNames dumps): the county of the nearest
   populated place, for every country that has a dump on disk.
3. A live reverse geocoder (the pipeline's cached Nominatim client), only when one is
   passed in and only when 1 and 2 had no answer.

The town, village or townland (``locality``) comes from the gazetteer only, so whether a
live service answered never changes a label. Answers are cached on disk by rounded point
and data version (:mod:`.cache`).

A point that resolves to no county raises :class:`~.model.PlaceUnknown` naming every
source and what it said. A point outside every polygon of an official set, beyond the
shore margin, whose nearest named place is in a county that set covers, is open water:
it raises rather than borrow the coast's county.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

from .boundaries import RegionSet
from .cache import PlaceCache
from .gazetteer import FEATURE_KINDS, GazetteerIndex, GazetteerRow
from .geo import bearing_deg, compass, valid_point
from .model import NamedFeature, PlaceUnknown, ResolvedPlace

logger = logging.getLogger(__name__)

#: Bump when a rule here changes what a point resolves to: it is part of every cache key
#: and of the heal retry fingerprint for a place-unknown failure.
RESOLVER_VERSION = "1"
#: A locality (town, village, townland) names a point only this close, in its county.
LOCALITY_KM = 3.0
#: The gazetteer's nearest populated place stands for the point's county this close.
GAZETTEER_COUNTY_KM = 10.0
#: How far past the shore margin an official set looks for the nearest county, as a
#: multiple of the margin (Ireland: 250 m x 200 = 50 km), to tell open water from a
#: country the set does not cover.
SEA_SEARCH_MARGINS = 200.0
#: Default search radius per feature kind, km: a peak is seen from much further away
#: than a beach.
FEATURE_RADIUS_KM: dict[str, float] = {
    "peak": 25.0,
    "pass": 10.0,
    "headland": 15.0,
    "island": 20.0,
    "lake": 10.0,
    "bay": 10.0,
    "beach": 6.0,
    "waterfall": 5.0,
    "valley": 8.0,
    "town": 8.0,
}
DEFAULT_FEATURE_KINDS = ("peak", "headland", "island", "beach", "lake", "bay", "pass", "waterfall")
#: Route points sampled when measuring feature distances (first and last always kept).
FEATURE_SAMPLE_MAX = 400
_UNRESOLVED = frozenset({"", "none", "null", "unknown"})


def _norm_county(name: str) -> str:
    text = " ".join(str(name or "").split()).casefold()
    for prefix in ("county ", "co. ", "co "):
        if text.startswith(prefix):
            text = text[len(prefix) :]
    for suffix in (" county", " parish", " borough"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
    return text


def _clean(value: Any) -> str:
    text = " ".join(str(value if value is not None else "").split())
    return "" if text.casefold() in _UNRESOLVED else text


class LiveGeocoder:
    """Anything with ``reverse_geocode_detailed(lat, lon) -> dict`` (Nominatim adapters)."""

    def reverse_geocode_detailed(
        self, latitude: float, longitude: float
    ) -> dict:  # pragma: no cover
        raise NotImplementedError


def _country_style(country: str):
    from gomoveshift.journal_day import regions  # noqa: PLC0415

    return regions.style(country)


def _county_style_label(country: str, county: str) -> str:
    """``County Kerry`` where the country writes counties that way, else as given."""
    from gomoveshift.journal_day import regions  # noqa: PLC0415

    return regions.label(country, county) if regions.style(country).prefix else county


def _stateless(country: str) -> bool:
    """Countries whose county label carries no first-level region (``County Kerry``)."""
    return bool(_country_style(country).prefix)


class PlaceResolver:
    def __init__(
        self,
        *,
        region_sets: Sequence[RegionSet] = (),
        gazetteer: Optional[GazetteerIndex] = None,
        live: Optional[Any] = None,
        cache: Optional[PlaceCache] = None,
    ):
        self.region_sets = list(region_sets)
        self.gazetteer = gazetteer
        self.live = live
        self.cache = cache or PlaceCache(None)

    # -- identity ------------------------------------------------------------------------

    @property
    def data_version(self) -> str:
        parts = [f"places-v{RESOLVER_VERSION}"]
        parts += [f"{rs.name}={rs.version}" for rs in self.region_sets]
        if self.gazetteer is not None and self.gazetteer.version:
            parts.append(self.gazetteer.version)
        if self.live is not None:
            parts.append("live")
        return "|".join(parts)

    # -- one point -----------------------------------------------------------------------

    def resolve(self, lat: float, lon: float) -> ResolvedPlace:
        """The county (and locality, when one is near) of ``lat, lon``; raises
        :class:`PlaceUnknown` when no source can name a county."""
        if not valid_point(lat, lon):
            raise PlaceUnknown("not a valid GPS fix", lat=float(lat or 0), lon=float(lon or 0))
        lat, lon = float(lat), float(lon)
        version = self.data_version
        cached = self.cache.get("place", lat, lon, version)
        if cached is not None:
            if cached.get("unknown"):
                raise PlaceUnknown(str(cached["unknown"]), lat=lat, lon=lon)
            return ResolvedPlace.from_dict(cached)
        try:
            place = self._resolve_uncached(lat, lon, version)
        except PlaceUnknown as unknown:
            if not unknown.transient:
                self.cache.put("place", lat, lon, version, {"unknown": unknown.reason})
            raise
        self.cache.put("place", lat, lon, version, place.to_dict())
        return place

    def resolve_or_none(self, lat: float, lon: float) -> Optional[ResolvedPlace]:
        try:
            return self.resolve(lat, lon)
        except PlaceUnknown:
            return None

    def label(self, lat: float, lon: float) -> str:
        return self.resolve(lat, lon).label

    def _resolve_uncached(self, lat: float, lon: float, version: str) -> ResolvedPlace:
        notes: list[str] = []
        covering: list[RegionSet] = []  # sets whose box holds the point but no polygon does
        county: Optional[dict] = None
        for rs in self.region_sets:
            if not rs.in_bounds(lat, lon):
                continue
            hit = rs.lookup(lat, lon, search=rs.margin * SEA_SEARCH_MARGINS)
            if hit is not None and hit.within_margin:
                r = hit.region
                county = {
                    "county": r.county, "state": r.state, "country": r.country,
                    "country_code": r.country_code,
                    "basis": "official_polygon" if hit.inside else "official_polygon_margin",
                    "source": rs.name,
                }  # fmt: skip
                break
            covering.append(rs)
            near = f"; nearest county {hit.region.county}" if hit is not None else ""
            notes.append(f"{rs.name}: outside every county polygon beyond the shore margin{near}")
        if county is None:
            county = self._gazetteer_county(lat, lon, notes)
            if county is not None:
                self._refuse_open_water(county, covering, "gazetteer", lat, lon, notes)
        transient = False
        if county is None and self.live is not None:
            county, transient = self._live_county(lat, lon, notes)
            if county is not None:
                self._refuse_open_water(county, covering, "nominatim", lat, lon, notes)
        if county is None:
            if self.gazetteer is None:
                notes.append("gazetteer: none on disk")
            if self.live is None:
                notes.append("live geocoder: not used")
            if not self.region_sets:
                notes.append("official boundaries: none on disk")
            reason = "no county-or-finer place: " + "; ".join(notes)
            raise PlaceUnknown(reason, lat=lat, lon=lon, transient=transient)
        locality, locality_km = self._locality(lat, lon, county)
        return ResolvedPlace(
            lat=lat, lon=lon, country=county["country"], country_code=county["country_code"],
            county=county["county"], state=county["state"], locality=locality,
            basis=county["basis"], sources=(county["source"],), data_version=version,
            locality_km=locality_km,
        )  # fmt: skip

    def _refuse_open_water(self, county, covering, source, lat, lon, notes) -> None:
        for rs in covering:
            if _norm_county(county["county"]) in {_norm_county(c) for c in rs.counties()}:
                notes.append(
                    f"{source}: nearest named place is in {county['county']}, a county "
                    f"{rs.name} covers, so the point is off its coast"
                )
                raise PlaceUnknown(
                    "open water: " + "; ".join(notes), lat=lat, lon=lon, transient=False
                )

    def _gazetteer_county(self, lat: float, lon: float, notes: list) -> Optional[dict]:
        gz = self.gazetteer
        if gz is None:
            return None
        for km, row in gz.near(lat, lon, GAZETTEER_COUNTY_KM):
            if row.code not in FEATURE_KINDS["town"]:
                continue
            found = self._row_county(row)
            if found is not None:
                found["source"] = f"gazetteer:{row.name}@{km:.1f}km"
                return found
        notes.append(
            f"gazetteer: no populated place with a county within {GAZETTEER_COUNTY_KM:g} km"
        )
        return None

    def _row_county(self, row: GazetteerRow) -> Optional[dict]:
        from gomoveshift.journal_day import regions  # noqa: PLC0415

        gz = self.gazetteer
        if gz is None:
            return None
        country = regions.country_name(row.cc) or row.cc
        name = _clean(gz.county_of(row))
        if not name:
            return None
        style = regions.style(country)
        if style.regions and regions.bare(country, name) not in style.regions:
            return None
        state = None if _stateless(country) else (_clean(gz.state_of(row)) or None)
        return {
            "county": _county_style_label(country, name), "state": state, "country": country,
            "country_code": row.cc, "basis": "gazetteer",
        }  # fmt: skip

    def _live_county(self, lat: float, lon: float, notes: list) -> tuple[Optional[dict], bool]:
        from gomoveshift.journal_day import regions  # noqa: PLC0415

        try:
            got = self.live.reverse_geocode_detailed(lat, lon)  # type: ignore[union-attr]
        except Exception as exc:  # noqa: BLE001 -- a live failure is a transient unknown
            notes.append(f"live geocoder failed: {type(exc).__name__}: {exc}")
            return None, True
        got = got if isinstance(got, dict) else {}
        country = _clean(got.get("country"))
        name = _clean(got.get("county"))
        if not (name and country):
            notes.append(
                f"live geocoder: no county (county={got.get('county')!r}, country={got.get('country')!r})"
            )
            return None, False
        cc = _clean(got.get("country_code")).upper() or regions.country_code(country)
        state = None if _stateless(country) else (_clean(got.get("state")) or None)
        return {
            "county": _county_style_label(country, name), "state": state, "country": country,
            "country_code": cc, "basis": "nominatim", "source": "nominatim",
        }, False  # fmt: skip

    def _locality(
        self, lat: float, lon: float, county: dict
    ) -> tuple[Optional[str], Optional[float]]:
        gz = self.gazetteer
        if gz is None:
            return None, None
        want = _norm_county(county["county"])
        for km, row in gz.near(lat, lon, LOCALITY_KM):
            if row.code not in FEATURE_KINDS["town"]:
                continue
            row_county = self._row_county(row)
            if row_county is not None and _norm_county(row_county["county"]) != want:
                continue  # the nearest town is over the county line: it does not name this point
            return row.name, round(km, 2)
        return None, None

    # -- several points ------------------------------------------------------------------

    def resolve_points(self, points: Iterable) -> list[ResolvedPlace]:
        """Every point resolved, in order; the first unknown raises (``reason`` says which)."""
        out = []
        for i, (lat, lon) in enumerate(_latlons(points)):
            try:
                out.append(self.resolve(lat, lon))
            except PlaceUnknown as exc:
                raise PlaceUnknown(
                    f"point {i}: {exc.reason}", lat=lat, lon=lon, transient=exc.transient
                ) from None
        return out

    def route_counties(self, points: Iterable) -> list[str]:
        """The county labels the points pass through, in travel order, each once."""
        seen: list[str] = []
        for place in self.resolve_points(points):
            if place.county_label not in seen:
                seen.append(place.county_label)
        return seen

    def route_label(self, points: Iterable) -> str:
        """``County Kerry`` for one county, ``County Kerry to County Cork`` for a route
        through several (travel order). Raises :class:`PlaceUnknown` on any unknown point."""
        counties = self.route_counties(points)
        if not counties:
            raise PlaceUnknown("no GPS points", lat=0.0, lon=0.0)
        return " to ".join(counties)

    # -- features near the route ---------------------------------------------------------

    @property
    def features_available(self) -> bool:
        return self.gazetteer is not None

    def nearby_features(
        self,
        points: Iterable,
        *,
        kinds: Optional[Sequence[str]] = None,
        radius_km: Optional[dict] = None,
        limit: Optional[int] = None,
    ) -> list[NamedFeature]:
        """Named features within each kind's radius of any route point: name, kind,
        distance and bearing from the nearest route point. Nearest first; ties by name.
        Empty when no gazetteer is on disk."""
        gz = self.gazetteer
        pts = _sample(list(_latlons(points)), FEATURE_SAMPLE_MAX)
        if gz is None or not pts:
            return []
        kinds = tuple(kinds or DEFAULT_FEATURE_KINDS)
        radii = {**FEATURE_RADIUS_KM, **(radius_km or {})}
        reach = max(radii.get(k, 10.0) for k in kinds)
        best: dict[int, tuple[float, int, GazetteerRow]] = {}
        for idx, (lat, lon) in enumerate(pts):
            for km, row in gz.near(lat, lon, reach):
                kind = row.kind
                if kind not in kinds or km > radii.get(kind, 10.0):
                    continue
                prev = best.get(row.geonameid)
                if prev is None or km < prev[0]:
                    best[row.geonameid] = (km, idx, row)
        out = []
        for km, idx, row in best.values():
            plat, plon = pts[idx]
            b = bearing_deg(plat, plon, row.lat, row.lon)
            out.append(
                NamedFeature(
                    name=row.name, kind=str(row.kind), lat=row.lat, lon=row.lon,
                    distance_km=round(km, 2), bearing_deg=b, compass=compass(b),
                    from_index=idx, source=gz.version, elevation_m=row.elevation_m,
                    feature_code=row.code,
                )
            )  # fmt: skip
        out.sort(key=lambda f: (f.distance_km, f.name, f.lat, f.lon))
        return out[:limit] if limit else out


def _latlons(points: Iterable) -> Iterable[tuple[float, float]]:
    """``(lat, lon)`` from dicts (``lat``/``lon`` or ``latitude``/``longitude``),
    objects with those attributes, ``(lat, lon)`` pairs or ``(t, lat, lon)`` triples."""
    for p in points or ():
        if isinstance(p, dict):
            lat = p.get("lat", p.get("latitude"))
            lon = p.get("lon", p.get("longitude", p.get("lng")))
        elif isinstance(p, (tuple, list)):
            lat, lon = (p[1], p[2]) if len(p) >= 3 else (p[0], p[1])
        else:
            lat = getattr(p, "lat", getattr(p, "latitude", None))
            lon = getattr(p, "lon", getattr(p, "longitude", None))
        yield float(lat), float(lon)  # type: ignore[arg-type]


def _sample(points: list, cap: int) -> list:
    if len(points) <= cap:
        return points
    step = (len(points) - 1) / (cap - 1)
    return [points[round(i * step)] for i in range(cap)]


# --- the process-wide default -----------------------------------------------------------


def gazetteer_dir() -> Path:
    from gomoveshift.paths import gms_cache_home  # noqa: PLC0415

    return Path(os.environ.get("GMS_GAZETTEER_DIR") or gms_cache_home() / "geonames")


def places_cache_dir() -> Path:
    from gomoveshift.paths import gms_cache_home  # noqa: PLC0415

    return Path(os.environ.get("GMS_PLACES_CACHE_DIR") or gms_cache_home() / "places")


def data_identity() -> str:
    """A cheap identity of the resolver and the place data on disk (no file is parsed):
    the resolver version, each gazetteer file's name and size, and which official boundary
    archives are cached. The heal retry fingerprint of a place-unknown failure."""
    from gomoveshift.pipeline.boundary_proof import CensusBoundaryProver  # noqa: PLC0415

    from .gazetteer import gazetteer_files  # noqa: PLC0415

    parts = [f"places-v{RESOLVER_VERSION}"]
    parts += [f"{p.name}:{p.stat().st_size}" for p in gazetteer_files(gazetteer_dir())]
    prover = CensusBoundaryProver()
    for filename, sha in (prover.ie_source, prover.sources["county"]):
        if (Path(prover.cache_dir) / filename).is_file():
            parts.append(f"{filename}:{sha[:12]}")
    return "|".join(parts)


_REGION_SETS: dict = {}


def _default_region_sets() -> list:
    """The official sets on disk, parsed once per process for each set of cached archives
    (a boundary file fetched later is picked up; an unchanged one is never re-read)."""
    from gomoveshift.pipeline.boundary_proof import CensusBoundaryProver  # noqa: PLC0415

    from .boundaries import default_region_sets  # noqa: PLC0415

    prover = CensusBoundaryProver()
    key = (
        str(prover.cache_dir),
        tuple(
            (Path(prover.cache_dir) / name).is_file()
            for name, _sha in (prover.ie_source, prover.sources["county"])
        ),
    )
    if key not in _REGION_SETS:
        _REGION_SETS[key] = default_region_sets(prover.cache_dir)
    return _REGION_SETS[key]


def default_resolver(*, live: Optional[Any] = None) -> PlaceResolver:
    """The resolver every caller should use: the official boundaries and gazetteer on
    disk, the shared answer cache, and ``live`` (the run's cached Nominatim client) as
    the last source when one is given."""
    from .gazetteer import load_gazetteer  # noqa: PLC0415

    return PlaceResolver(
        region_sets=_default_region_sets(),
        gazetteer=load_gazetteer(gazetteer_dir()),
        live=live,
        cache=PlaceCache(places_cache_dir()),
    )


def resolve_place(lat: float, lon: float, *, live: Optional[Any] = None) -> ResolvedPlace:
    return default_resolver(live=live).resolve(lat, lon)


def place_label(lat: float, lon: float, *, live: Optional[Any] = None) -> str:
    """The on-screen label of one photo stop or fix: county or finer. Raises
    :class:`PlaceUnknown` (a run must block, never print a country alone)."""
    return default_resolver(live=live).resolve(lat, lon).label


def nearby_features(points: Iterable, **kwargs: Any) -> list[NamedFeature]:
    return default_resolver().nearby_features(points, **kwargs)


def bracket_geocode_fn(live: Optional[Any]) -> Callable[[float, float], Optional[dict]]:
    """A ``geocode_fn`` for :func:`gomoveshift.pipeline.bracket_route.resolve_bracket_route`:
    the resolver's county for each fix (official polygon first), answered in the
    ``{county, state, country}`` shape the bracket rules read. A fix the resolver cannot
    place offline falls back to ``live`` exactly as before (one call, its own answer), so
    nothing that resolved yesterday stops."""
    resolver = default_resolver(live=None)

    def geocode(lat: float, lon: float) -> Optional[dict]:
        try:
            return resolver.resolve(lat, lon).geocode_dict()
        except PlaceUnknown as exc:
            logger.info("bracket fix %.5f,%.5f: %s", lat, lon, exc.reason)
            if live is None:
                return None
            return live.reverse_geocode_detailed(lat, lon)

    return geocode
