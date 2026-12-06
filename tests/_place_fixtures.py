"""Offline fixtures for the place resolver: official-boundary-shaped files built in
memory (a Tailte GeoJSON in ITM, a TIGER-shaped county zip) and a GeoNames-format
gazetteer, so no test downloads or calls anything.

The county shapes are rough boxes around the real counties, enough to put each named
fixture point in the county it is really in.
"""

from __future__ import annotations

import hashlib
import io
import json
import struct
import zipfile
from pathlib import Path

from gomoveshift.pipeline.boundary_proof import _IE_SOURCE, _SOURCES, CensusBoundaryProver, itm
from gomoveshift.places.boundaries import ireland_region_set, us_region_set
from gomoveshift.places.cache import PlaceCache
from gomoveshift.places.gazetteer import load_gazetteer
from gomoveshift.places.resolver import PlaceResolver

GAZETTEER_DIR = Path(__file__).parent / "fixtures" / "places"

#: (lat, lon) of each fixture point, and what it really is.
POINTS = {
    "kerry_killarney": (52.0599, -9.5044),  # Killarney, County Kerry
    "kerry_ring": (51.8400, -10.1600),  # by Waterville, Ring of Kerry
    "donegal": (54.6540, -8.1100),  # Donegal town, County Donegal
    "mizen_head": (51.4500, -9.8180),  # Mizen Head, County Cork
    "baltimore_ie": (51.4835, -9.3670),  # Baltimore, County Cork (the GMS Ireland drive)
    "cork_city": (51.8985, -8.4756),
    "baltimore_md": (39.2904, -76.6122),  # Baltimore city, Maryland
    "ace_basin_colleton": (32.6000, -80.5500),  # ACE Basin, Colleton County SC
    "ace_basin_charleston": (32.6500, -80.3000),  # ACE Basin, Charleston County SC
    "offshore_atlantic": (53.0000, -13.5000),  # far out in the Atlantic, no set covers it
    "offshore_cork": (51.2500, -10.0000),  # 16 km off the Cork coast, inside Ireland's box
    "off_crookhaven": (51.3850, -9.7270),  # 1.7 km off the coast, a Cork town in reach
    "mizen_shore_gap": (51.4028, -9.8180),  # 150 m off the Cork polygon: GPS error at the cliff
}

_IE_BOXES = {
    "KERRY": [(-10.60, 51.70, -9.35, 52.60)],
    "CORK": [(-10.30, 51.40, -7.80, 51.70), (-9.35, 51.70, -7.80, 52.35)],
    "DONEGAL": [(-8.80, 54.45, -6.90, 55.45)],
}
_US_BOXES = [
    ("Colleton County", "Colleton", "45", (-80.95, 32.40, -80.35, 33.20)),
    ("Charleston County", "Charleston", "45", (-80.35, 32.45, -79.40, 33.20)),
    ("Baltimore city", "Baltimore", "24", (-76.71, 39.20, -76.53, 39.37)),
    ("Baltimore County", "Baltimore", "24", (-76.90, 39.37, -76.35, 39.72)),
]


def tailte_geojson(boxes: dict = _IE_BOXES) -> bytes:
    features = []
    for name, parts in boxes.items():
        for w, s, e, n in parts:
            ring = [list(itm(lat, lon)) for lon, lat in ((w, s), (e, s), (e, n), (w, n), (w, s))]
            features.append(
                {
                    "type": "Feature",
                    "properties": {"ENG_NAME_VALUE": name},
                    "geometry": {"type": "Polygon", "coordinates": [ring]},
                }
            )
    doc = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "EPSG:2157"}},
        "features": features,
    }
    return json.dumps(doc).encode()


def tiger_zip(records=_US_BOXES) -> bytes:
    """A TIGER-shaped county archive: DBF (NAME, NAMELSAD, STATEFP), SHP, SHX."""
    fields = [("NAME", 40), ("NAMELSAD", 60), ("STATEFP", 2)]
    header_len = 32 + 32 * len(fields) + 1
    record_len = 1 + sum(size for _, size in fields)
    dbf = bytearray(header_len + record_len * len(records) + 1)
    dbf[0] = 3
    struct.pack_into("<IHH", dbf, 4, len(records), header_len, record_len)
    for i, (field, size) in enumerate(fields):
        start = 32 + 32 * i
        dbf[start : start + len(field)] = field.encode()
        dbf[start + 11] = ord("C")
        dbf[start + 16] = size
    dbf[header_len - 1] = 13
    shp_body = b""
    shx_entries = b""
    offset = 100
    for i, (namelsad, name, statefp, (w, s, e, n)) in enumerate(records):
        row = (" " + name.ljust(40) + namelsad.ljust(60) + statefp).encode()
        at = header_len + i * record_len
        dbf[at : at + len(row)] = row
        ring = [(w, s), (w, n), (e, n), (e, s), (w, s)]  # clockwise
        body = struct.pack("<i4dii", 5, w, s, e, n, 1, len(ring)) + struct.pack("<i", 0)
        body += b"".join(struct.pack("<dd", *pt) for pt in ring)
        record = struct.pack(">ii", i + 1, len(body) // 2) + body
        shx_entries += struct.pack(">ii", offset // 2, len(body) // 2)
        shp_body += record
        offset += len(record)
    dbf[-1] = 26
    shp = bytearray(100) + shp_body
    shx = bytearray(100) + shx_entries
    for header, length in ((shp, len(shp)), (shx, len(shx))):
        struct.pack_into(">i", header, 0, 9994)
        struct.pack_into(">i", header, 24, length // 2)
        struct.pack_into("<ii", header, 28, 1000, 5)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("tl_fixture_county.dbf", bytes(dbf))
        z.writestr("tl_fixture_county.shp", bytes(shp))
        z.writestr("tl_fixture_county.shx", bytes(shx))
    return out.getvalue()


def fixture_prover(directory: Path) -> CensusBoundaryProver:
    directory.mkdir(parents=True, exist_ok=True)
    ie, us = tailte_geojson(), tiger_zip()
    (directory / _IE_SOURCE[0]).write_bytes(ie)
    (directory / _SOURCES["county"][0]).write_bytes(us)
    return CensusBoundaryProver(
        cache_dir=directory,
        ie_source=(_IE_SOURCE[0], hashlib.sha256(ie).hexdigest()),
        sources={**_SOURCES, "county": (_SOURCES["county"][0], hashlib.sha256(us).hexdigest())},
    )


def fixture_region_sets(directory: Path) -> list:
    prover = fixture_prover(directory)
    return [s for s in (ireland_region_set(prover), us_region_set(prover)) if s is not None]


def fixture_resolver(tmp_path: Path, *, live=None, gazetteer=True, boundaries=True, cache=True):
    return PlaceResolver(
        region_sets=fixture_region_sets(tmp_path / "boundaries") if boundaries else (),
        gazetteer=load_gazetteer(GAZETTEER_DIR) if gazetteer else None,
        live=live,
        cache=PlaceCache(tmp_path / "place-cache") if cache else None,
    )


class NoNetwork:
    """A live geocoder that must never be asked: an offline answer was expected."""

    calls = 0

    def reverse_geocode_detailed(self, latitude, longitude):
        NoNetwork.calls += 1
        raise AssertionError(f"live geocoder called for {latitude},{longitude}")


class FakeLive:
    """A live geocoder answering from a table (the cached Nominatim client's shape)."""

    def __init__(self, table: dict, *, fail: bool = False):
        self.table = table
        self.fail = fail
        self.calls: list = []

    def reverse_geocode_detailed(self, latitude, longitude):
        self.calls.append((latitude, longitude))
        if self.fail:
            raise ConnectionError("Nominatim unreachable")
        best = min(
            self.table.items(),
            key=lambda kv: abs(kv[0][0] - latitude) + abs(kv[0][1] - longitude),
            default=None,
        )
        return dict(best[1]) if best else {}
