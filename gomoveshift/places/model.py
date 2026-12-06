"""What the place resolver answers: a resolved place, a named feature, or ``PlaceUnknown``."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

#: Levels a :class:`ResolvedPlace` can carry, finest first. Anything broader than
#: ``county`` (a state, a province, a country) is never a place label on its own.
LEVELS = ("locality", "county")


class PlaceUnknown(ValueError):  # noqa: N818 -- the name callers and the CI gate use
    """No county-or-finer place could be resolved for a point.

    ``reason`` says why, naming every source asked and what each said, so a caller can
    log it once and move on. ``transient`` is true only when a live source failed
    (the same point may resolve later); a definitive unknown (open sea, no source
    covers the point) is ``False`` and is cached like any answer.
    """

    def __init__(self, reason: str, *, lat: float, lon: float, transient: bool = False):
        self.reason = reason
        self.lat = float(lat)
        self.lon = float(lon)
        self.transient = bool(transient)
        super().__init__(f"PlaceUnknown at {self.lat:.5f},{self.lon:.5f}: {reason}")


@dataclass(frozen=True)
class ResolvedPlace:
    """A point resolved to county level or finer.

    ``county`` is the county (or county equivalent: a US independent city, a GeoNames
    second-level admin area) the point lies in, written the way that country writes
    it (``County Kerry``, ``Colleton County``). ``state`` is the first-level region
    where the country names it beside a county (``South Carolina``), else ``None``.
    ``locality`` is a town, village or townland within ``LOCALITY_KM`` that lies in
    the same county, when one is known. ``basis`` names how the county was found
    (``official_polygon``, ``official_polygon_margin``, ``gazetteer``, ``nominatim``)
    and ``sources`` every source that agreed.
    """

    lat: float
    lon: float
    country: str
    country_code: str
    county: str
    state: Optional[str]
    locality: Optional[str]
    basis: str
    sources: tuple[str, ...]
    data_version: str
    locality_km: Optional[float] = None

    @property
    def level(self) -> str:
        return "locality" if self.locality else "county"

    @property
    def county_label(self) -> str:
        """``County Kerry`` / ``Colleton County, SC`` / ``<county>, <state>``."""
        from gomoveshift.pipeline.geo_constants import US_STATE_ABBREVS  # noqa: PLC0415

        if self.state:
            return f"{self.county}, {US_STATE_ABBREVS.get(self.state, self.state)}"
        return self.county

    @property
    def label(self) -> str:
        """The on-screen label: ``Waterville, County Kerry`` or the county label."""
        if self.locality:
            return f"{self.locality}, {self.county_label}"
        return self.county_label

    def geocode_dict(self) -> dict:
        """The ``{county, state, country}`` shape the Nominatim adapters answer, for
        callers (the bracket route) written against that shape."""
        return {
            "county": self.county,
            "state": self.state,
            "country": self.country,
            "country_code": self.country_code.lower(),
            "town": self.locality,
        }

    def to_dict(self) -> dict:
        out = asdict(self)
        out["sources"] = list(self.sources)
        out["label"] = self.label
        out["level"] = self.level
        return out

    @classmethod
    def from_dict(cls, data: dict) -> "ResolvedPlace":
        return cls(
            lat=float(data["lat"]),
            lon=float(data["lon"]),
            country=str(data["country"]),
            country_code=str(data["country_code"]),
            county=str(data["county"]),
            state=data.get("state") or None,
            locality=data.get("locality") or None,
            basis=str(data["basis"]),
            sources=tuple(data.get("sources") or ()),
            data_version=str(data["data_version"]),
            locality_km=(
                float(data["locality_km"]) if data.get("locality_km") is not None else None
            ),
        )


@dataclass(frozen=True)
class NamedFeature:
    """A named place near the route: a peak, beach, headland, lake, island, bay, town.

    ``distance_km`` and ``bearing_deg`` are measured from the route point nearest the
    feature (``from_index`` into the points given), so a label can say "Carrauntoohil,
    14 km NE". ``elevation_m`` is the gazetteer's height where it has one.
    """

    name: str
    kind: str
    lat: float
    lon: float
    distance_km: float
    bearing_deg: float
    compass: str
    from_index: int
    source: str
    elevation_m: Optional[int] = None
    feature_code: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return f"{self.name} ({self.distance_km:.0f} km {self.compass})"

    def to_dict(self) -> dict:
        out = asdict(self)
        out["label"] = self.label
        return out
