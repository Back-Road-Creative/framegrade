"""Phase D re-measures a Short's route record that has no ``bins`` before it composes text.

ACE Basin (sc-2026-02-22-ace-basin, heal job 654464f5, 2026-12-05): the heal resumed the
drive at phase D, which read the day sidecar's route record as it was, measured before
the zero-tolerance place gate. The publish plan then said the Short "will be refused at
enqueue ... route record has no 'bins'", and nothing re-measured it. Phase D now
re-measures such a row from the day's persisted GPS points with the same measurement
the render used (``route_claims.measure_short_route``), and writes it back.
"""

from __future__ import annotations

import json

from gomoveshift.pipeline.drive_phases import phase_d_scheduling as pd
from gomoveshift.pipeline.route_claims import recheck_place_text

DATE = "2026-02-22"


class _Geo:
    calls = 0

    def reverse_geocode_detailed(self, lat, lon):
        _Geo.calls += 1
        county = "Colleton County" if lon < -80.35 else "Charleston County"
        return {"county": county, "state": "South Carolina", "country": "United States"}


def _stages(tmp_path, rows, *, points=True):
    stages = tmp_path / "_stages"
    (stages / f"day_{DATE}" / "shorts").mkdir(parents=True)
    if points:
        pts = [[float(t), 32.60, -80.55] for t in range(0, 600)]
        (stages / f"gps_points_{DATE}.json").write_text(json.dumps(pts))
    sidecar = stages / f"shorts_ost_audit_{DATE}.json"
    sidecar.write_text(json.dumps({"date": DATE, "lfs": [], "shorts": rows}))
    shorts = [stages / f"day_{DATE}" / "shorts" / f"short_{r['rank']:02d}.mp4" for r in rows]
    return sidecar, shorts


def _row(rank, start, end, record):
    return {"rank": rank, "parent_lf_index": 1, "start_sec": start, "end_sec": end,
            "route_record": record}  # fmt: skip


def test_a_binless_record_is_re_measured_and_persisted(tmp_path):
    sidecar, shorts = _stages(
        tmp_path, [_row(1, 100.0, 130.0, {"label": "ACE Basin"}), _row(2, 200.0, 220.0, None)]
    )
    records = pd._per_short_sidecar_route_records(shorts, geocoder_factory=_Geo)
    assert all(r and r["bins"] for r in records)
    assert recheck_place_text(records[0], "Colleton County, South Carolina") == []
    saved = {r["rank"]: r["route_record"] for r in json.loads(sidecar.read_text())["shorts"]}
    assert saved == {1: records[0], 2: records[1]}
    _Geo.calls = 0
    assert pd._per_short_sidecar_route_records(shorts, geocoder_factory=_Geo) == records
    assert _Geo.calls == 0  # measured once: the next read is the persisted record


def test_a_measured_record_is_never_re_measured(tmp_path):
    good = {"bins": [{"t": 0}], "label": "kept"}
    sidecar, shorts = _stages(tmp_path, [_row(1, 100.0, 130.0, good)])
    before = sidecar.read_bytes()

    def no_geocoder():
        raise AssertionError("a measured record needs no geocoder")

    assert pd._per_short_sidecar_route_records(shorts, geocoder_factory=no_geocoder) == [good]
    assert sidecar.read_bytes() == before


def test_without_points_a_fix_in_range_or_a_geocoder_the_row_stays_as_it_was(tmp_path):
    old = {"label": "ACE Basin"}
    sidecar, shorts = _stages(tmp_path / "a", [_row(1, 100.0, 130.0, old)], points=False)
    assert pd._per_short_sidecar_route_records(shorts, geocoder_factory=_Geo) == [old]
    sidecar, shorts = _stages(tmp_path / "b", [_row(1, 900.0, 930.0, old)])  # no fix in range
    assert pd._per_short_sidecar_route_records(shorts, geocoder_factory=_Geo) == [old]
    sidecar, shorts = _stages(tmp_path / "c", [_row(1, 100.0, 130.0, old)])
    assert pd._per_short_sidecar_route_records(shorts, geocoder_factory=lambda: None) == [old]

    def broken():
        raise RuntimeError("gps_journey not importable")

    assert pd._per_short_sidecar_route_records(shorts, geocoder_factory=broken) == [old]
    assert json.loads(sidecar.read_text())["shorts"][0]["route_record"] == old


def test_a_failed_measurement_or_a_bad_row_never_raises(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise ValueError("cannot measure")

    monkeypatch.setattr("gomoveshift.pipeline.route_claims.measure_short_route", boom)
    old = {"label": "ACE Basin"}
    rows = [_row(1, 100.0, 130.0, old), {"rank": 2, "start_sec": "x", "end_sec": 3}]
    sidecar, shorts = _stages(tmp_path, rows)
    before = sidecar.read_bytes()
    assert pd._per_short_sidecar_route_records(shorts, geocoder_factory=_Geo) == [old, None]
    assert sidecar.read_bytes() == before  # nothing re-measured, nothing written
