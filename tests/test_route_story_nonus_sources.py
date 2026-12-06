"""Route Story prepare outside the United States: Copernicus + EOX Sentinel-2 cloudless.

3DEP and NAIP cover the United States only. A track elsewhere must choose
Copernicus GLO-30 for terrain and EOX's Sentinel-2 cloudless 2016 layer for
imagery, decided from the bbox and never by catching a network error. Network
access is always a fake here.
"""

from __future__ import annotations

import io
import json
from datetime import date
from pathlib import Path

import numpy as np
import pytest
import test_route_story_prepare as base
from test_route_story_prepare import (
    _FAKE_IMAGE_CAP_PX,
    RECORDED_ON,
    FakeResponse,
    FakeSession,
    _fake_fetch_maplibre,
    _gpx,
    _image_bytes,
    _prepare,
)

from PIL import Image

from gomoveshift.pipeline.route_story import prepare
from gomoveshift.pipeline.route_story import sources as src
from gomoveshift.pipeline.route_story.scene import vendor as vendor_mod

DONEGAL_GPX = """<?xml version="1.0"?>
<gpx>
<trk><trkseg>
<trkpt lat="54.80" lon="-8.47"><ele>20</ele><time>2026-12-05T11:00:00Z</time></trkpt>
<trkpt lat="54.83" lon="-8.38"><ele>60</ele><time>2026-12-05T11:30:00Z</time></trkpt>
<trkpt lat="54.85" lon="-8.30"><ele>90</ele><time>2026-12-05T12:00:00Z</time></trkpt>
</trkseg></trk>
</gpx>
"""

DONEGAL_DAY = date(2026, 12, 5)
DONEGAL_BBOX = (-8.47, 54.80, -8.30, 54.85)
SC_BBOX = (-83.50, 35.25, -83.46, 35.27)


def _jpeg_bytes(array: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(array.astype(np.uint8), mode="RGB").save(buf, format="JPEG")
    return buf.getvalue()


class NonUsSession(FakeSession):
    """Serves Copernicus + EOX; any USGS call is a test failure."""

    def get(self, url, *, params=None, timeout=None, headers=None):
        if "nationalmap.gov" in url:
            self.calls.append({"url": url, "params": params, "headers": headers})
            raise AssertionError(f"US-only source contacted for a non-US track: {url}")
        if "tiles.maps.eox.at" in url:
            self.calls.append({"url": url, "params": params, "headers": headers})
            w = min(int(params["WIDTH"]), _FAKE_IMAGE_CAP_PX)
            h = min(int(params["HEIGHT"]), _FAKE_IMAGE_CAP_PX)
            return FakeResponse(_image_bytes(np.full((h, w, 3), 90, dtype=np.uint8)))
        return super().get(url, params=params, timeout=timeout, headers=headers)


class _Recorder:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[dict] = []

    def get(self, url, *, params=None, timeout=None, headers=None):
        call = {"url": url, "params": params, "timeout": timeout, "headers": headers}
        self.calls.append(call)
        return self.handler(call)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GMS_ROUTE_STORY_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(vendor_mod, "_verify_sri", lambda data, sri: None)


def test_us_coverage_decided_from_the_bbox() -> None:
    assert src.bbox_in_us_coverage(SC_BBOX) is True
    assert src.bbox_in_us_coverage(DONEGAL_BBOX) is False
    # Alaska and Hawaii are 3DEP territory too.
    assert src.bbox_in_us_coverage((-150.0, 61.0, -149.9, 61.1)) is True
    assert src.bbox_in_us_coverage((-155.6, 19.4, -155.5, 19.5)) is True
    # A box that straddles the edge of coverage is not wholly covered.
    assert src.bbox_in_us_coverage((-130.0, 40.0, -120.0, 41.0)) is False


def test_eox_fetcher_builds_a_wms_130_request_and_carries_provenance() -> None:
    def handler(call):
        params = call["params"]
        assert call["url"] == "https://tiles.maps.eox.at/wms"
        assert params["LAYERS"] == "s2cloudless"
        assert params["VERSION"] == "1.3.0"
        assert params["CRS"] == "EPSG:4326"
        assert params["FORMAT"] == "image/jpeg"
        south, west, north, east = (float(v) for v in params["BBOX"].split(","))
        assert south < north and west < east
        assert south >= DONEGAL_BBOX[1] - 1e-9 and north <= DONEGAL_BBOX[3] + 1e-9
        arr = np.full((int(params["HEIGHT"]), int(params["WIDTH"]), 3), 100, dtype=np.uint8)
        return FakeResponse(_jpeg_bytes(arr))

    session = _Recorder(handler)
    raster = src.fetch_eox_s2cloudless_imagery(session, DONEGAL_BBOX, metres_per_px=200.0)
    assert session.calls
    assert raster.provenance.name == src.EOX_S2CLOUDLESS_PROVENANCE_NAME
    assert "2016" in raster.provenance.name
    assert "CC BY 4.0" in raster.provenance.licence
    assert raster.provenance.attribution == (
        "Sentinel-2 cloudless - https://s2maps.eu by EOX IT Services GmbH "
        "(Contains modified Copernicus Sentinel data 2016)"
    )


def test_eox_fetcher_refuses_blank_imagery() -> None:
    def handler(call):
        arr = np.zeros((int(call["params"]["HEIGHT"]), int(call["params"]["WIDTH"]), 3))
        return FakeResponse(_jpeg_bytes(arr))

    with pytest.raises(src.SourceCoverageError):
        src.fetch_eox_s2cloudless_imagery(_Recorder(handler), DONEGAL_BBOX, metres_per_px=200.0)


def test_eox_host_is_in_the_allow_list() -> None:
    assert "tiles.maps.eox.at" in src.SOURCE_HOSTS


def test_donegal_prepare_chooses_copernicus_and_eox(tmp_path: Path) -> None:
    session = NonUsSession()
    report = _prepare(
        _gpx(tmp_path, DONEGAL_GPX), session, _fake_fetch_maplibre, recorded_on=DONEGAL_DAY
    )
    urls = [c["url"] for c in session.calls]
    assert not any("nationalmap.gov" in u for u in urls)
    assert any("copernicus-dem-30m" in u for u in urls)
    assert any("tiles.maps.eox.at" in u for u in urls)
    assert report.terrain_source == src.COPERNICUS_PROVENANCE_NAME
    assert report.terrain_fallback_used is False
    assert report.imagery_source == src.EOX_S2CLOUDLESS_PROVENANCE_NAME
    assert report.verify_problems == []


def test_donegal_bundle_carries_provenance_and_attribution(tmp_path: Path) -> None:
    report = _prepare(
        _gpx(tmp_path, DONEGAL_GPX),
        NonUsSession(),
        _fake_fetch_maplibre,
        recorded_on=DONEGAL_DAY,
    )
    manifest_text = (report.bundle_dir / "manifest.json").read_text(encoding="utf-8")
    manifest = json.loads(manifest_text)
    assert src.EOX_S2CLOUDLESS_PROVENANCE_NAME in manifest_text
    assert "Contains modified Copernicus Sentinel data 2016" in manifest_text
    assert "CC BY 4.0" in manifest_text
    assert manifest["terrain"]["sources"][0]["name"] == src.COPERNICUS_PROVENANCE_NAME


def test_donegal_prepare_is_found_again_from_cache(tmp_path: Path) -> None:
    gpx = _gpx(tmp_path, DONEGAL_GPX)
    first = _prepare(gpx, NonUsSession(), _fake_fetch_maplibre, recorded_on=DONEGAL_DAY)
    again = prepare.find_prepared_bundle(
        gpx,
        recorded_on=DONEGAL_DAY,
        regional_margin_km=base._SMALL_REGIONAL_MARGIN_KM,
        terrain_zooms=base._SMALL_TERRAIN_ZOOMS,
    )
    assert again == first.bundle_dir


def test_south_carolina_prepare_still_chooses_3dep_and_naip(tmp_path: Path) -> None:
    class UsSession(FakeSession):
        def get(self, url, *, params=None, timeout=None, headers=None):
            assert "tiles.maps.eox.at" not in url, "EOX contacted for a US track"
            return super().get(url, params=params, timeout=timeout, headers=headers)

    session = UsSession()
    report = _prepare(_gpx(tmp_path), session, _fake_fetch_maplibre, recorded_on=RECORDED_ON)
    urls = [c["url"] for c in session.calls]
    assert any("3DEPElevation" in u for u in urls)
    assert any("NAIPImagery" in u for u in urls)
    assert report.terrain_source == src.DEM_3DEP_PROVENANCE_NAME
    assert report.imagery_source == src.NAIP_PROVENANCE_NAME
    assert report.terrain_fallback_used is False
