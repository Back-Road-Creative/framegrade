"""The queue drain reruns the render's full place rule before an upload.

Joe, 2026-12-01: "I always get hammered on the names." A Short queued before the
0.5 km / landmark rule (framegrade #730) still carries its old title and burned label.
``place_label_gate.full_place_problem`` re-checks every place the title names and the
burned label against the clip's own GPS, with the render's own rule
(``gps_enrichment.settlement_trace_problem``), and the drain holds a Short that fails.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from gomoveshift.publishing.dispatch import drain_queue
from gomoveshift.publishing.place_label_gate import (
    PLACE_LABEL_HOLD_KIND,
    find_clip_sources,
    full_place_problem,
    row_place_label_check,
    title_places,
)
from gomoveshift.publishing.queue import enqueue, open_queue_db

DATE = "2025-09-19"
NOW = "2026-12-01T15:00:00+00:00"
# The clip runs west along a road at 51.62 N; each fix is ~70 m apart.
FIXES = [(100.0 + i, 51.6200, -8.8900 - 0.001 * i) for i in range(38)]
ON_ROAD = (51.6203, -8.8950)  # ~35 m off the road
ONE_KM_OFF = (51.6290, -8.8950)
TWENTY_KM_OFF = (51.7060, -8.5220)


def _record(title, *, regions=("County Cork",), bracket=None, rank=6, lf=1, secs=38.0):
    return SimpleNamespace(
        project_name="proj",
        short_index=rank,
        lf_index=lf,
        recording_date=DATE,
        media=SimpleNamespace(path=f"/out/shorts/short_{rank:03d}.mp4", duration_seconds=secs),
        payloads=SimpleNamespace(youtube=SimpleNamespace(title=title, description="d", tags=())),
        sampled_regions=tuple(regions),
        sampled_roads=(),
        route_record=None,
        bracket_route=bracket,
        place_variety={},
    )


def _stages(tmp_path, *, ost="County Cork", fixes=FIXES, rank=6, lf=1, start=100.0, end=138.0):
    stages = tmp_path / "_stages"
    stages.mkdir(exist_ok=True)
    audit = {
        "date": DATE,
        "shorts": [
            {
                "rank": rank,
                "parent_lf_index": lf,
                "start_sec": start,
                "end_sec": end,
                "ost_text": ost,
            }
        ],
    }
    (stages / f"shorts_ost_audit_{DATE}.json").write_text(json.dumps(audit))
    if fixes is not None:
        (stages / f"gps_points_{DATE}.json").write_text(json.dumps([list(p) for p in fixes]))
    return stages


def _hits(*hits):
    """A forward geocoder that answers every query with ``hits``."""
    calls = []

    def places(query):
        calls.append(query)
        return list(hits)

    places.calls = calls
    return places


def _no_destination(_points):
    return None


def _check(record, stages, places, destination=_no_destination):
    return full_place_problem(record, [stages], places_fn=places, destination_fn=destination)


# ── which places a title names ────────────────────────────────────────────


@pytest.mark.parametrize(
    "title, places",
    [
        ("Sep 19, 1st stretch: 38 seconds, Owenahincha", ["Owenahincha"]),
        ("Sep 19, 2nd stretch: Clonakilty, on a Friday", ["Clonakilty"]),
        ("Sep 19, 3rd stretch: Kinsale, County Cork", ["County Cork", "Kinsale"]),
        ("Sep 19, 1st stretch: 38 seconds on a Friday", []),
        ("A drive along the coast of County Cork, Ireland", ["County Cork"]),
        # The drive lead (social_generator.DRIVE_TITLE_LEAD) is not part of the place:
        # lead_repair re-titled place-only reels this way on 2026-12-07.
        ("Sep 19, 3rd stretch: Driving through County Cork, on a Friday", ["County Cork"]),
        ("Sep 19, 4th stretch: 38 seconds, Driving through Clonakilty", ["Clonakilty"]),
    ],
)
def test_title_places(title, places):
    assert sorted(title_places(_record(title))) == sorted(places)


# ── the rule ───────────────────────────────────────────────────────────────


def test_galley_6_townland_on_the_road_is_held(tmp_path):
    """Owenahincha is a townland, not a town: the render now burns the county."""
    places = _hits(("Owenahincha", *ON_ROAD, "place", "townland"))
    problem = _check(
        _record("Sep 19, 1st stretch: 38 seconds, Owenahincha"), _stages(tmp_path), places
    )
    assert problem is not None and "Owenahincha" in problem and "no town" in problem


def test_a_town_the_clip_is_at_passes(tmp_path):
    places = _hits(("Rosscarbery", *ON_ROAD, "place", "village"))
    assert _check(_record("Sep 19, 1st stretch: Rosscarbery"), _stages(tmp_path), places) is None


def test_a_town_a_kilometre_off_is_held(tmp_path):
    places = _hits(("Rosscarbery", *ONE_KM_OFF, "place", "village"))
    problem = _check(_record("Sep 19, 1st stretch: Rosscarbery"), _stages(tmp_path), places)
    assert problem is not None and "0.5 km" in problem


def test_the_parent_drives_destination_is_held(tmp_path):
    """The long-form ran to Kinsale; this clip is 20 km short of it."""
    places = _hits(("Kinsale", *TWENTY_KM_OFF, "place", "town"))
    problem = _check(_record("Sep 19, 1st stretch: Kinsale"), _stages(tmp_path), places)
    assert problem is not None and "Kinsale" in problem


def test_a_town_sharing_a_nearby_beachs_name_is_held(tmp_path):
    places = _hits(
        ("Owenahincha", *ON_ROAD, "place", "village"),
        ("Owenahincha Beach", *ONE_KM_OFF, "natural", "beach"),
    )
    problem = _check(_record("Sep 19, 1st stretch: Owenahincha"), _stages(tmp_path), places)
    assert problem is not None and "Owenahincha Beach" in problem


def test_a_voted_county_needs_no_lookup(tmp_path):
    places = _hits()
    assert _check(_record("Sep 19, 1st stretch: County Cork"), _stages(tmp_path), places) is None
    assert places.calls == []


def test_the_burned_label_is_checked_too(tmp_path):
    """A county title cannot carry a burned townland past the check."""
    places = _hits(("Owenahincha", *ON_ROAD, "place", "townland"))
    stages = _stages(tmp_path, ost="Owenahincha, Munster")
    problem = _check(_record("Sep 19, 1st stretch: County Cork"), stages, places)
    assert problem is not None and problem.startswith("on-screen label names 'Owenahincha'")


def test_a_destination_the_clip_is_inside_passes(tmp_path):
    places = _hits()
    problem = _check(
        _record("Sep 19, 1st stretch: Galley Head Lighthouse"),
        _stages(tmp_path),
        places,
        destination=lambda _pts: "Galley Head Lighthouse",
    )
    assert problem is None


def test_a_geocoder_failure_holds(tmp_path):
    def broken(_query):
        raise OSError("nominatim down")

    problem = _check(_record("Sep 19, 1st stretch: Rosscarbery"), _stages(tmp_path), broken)
    assert problem is not None and "geocoder failed" in problem


def test_sources_gone_hold_a_town(tmp_path):
    problem = _check(_record("Sep 19, 1st stretch: Rosscarbery"), tmp_path / "gone", _hits())
    assert problem is not None and "can't be found" in problem


def test_sources_gone_do_not_hold_a_county(tmp_path):
    assert _check(_record("Sep 19, 1st stretch: County Cork"), tmp_path / "gone", _hits()) is None


# ── a clip with no GPS ─────────────────────────────────────────────────────

DATED = {"label": "Ireland (Sep 19, 2025)", "level": "country_dated", "gap_h": 40.0}


def test_a_gps_less_clip_cannot_name_a_town(tmp_path):
    stages = _stages(tmp_path, fixes=None, ost="Ireland (Sep 19, 2025)")
    record = _record(
        "Sep 19, 1st stretch: 38 seconds, Clonakilty", regions=("Ireland (Sep 19, 2025)",)
    )
    problem = _check(record, stages, _hits())
    assert problem is not None and "no GPS" in problem


def test_a_gps_less_clip_with_its_drives_county_passes(tmp_path):
    bracket = {"label": "County Cork", "level": "county", "gap_h": 1.0}
    stages = _stages(tmp_path, fixes=None, ost="County Cork")
    record = _record("Sep 19, 1st stretch: County Cork", bracket=bracket)
    assert _check(record, stages, _hits()) is None


def test_find_clip_sources_refuses_a_clip_of_another_length(tmp_path):
    stages = _stages(tmp_path, end=160.0)
    sources, why = find_clip_sources(_record("t"), [stages])
    assert sources is None and "spans 60 s" in why


# ── the drain ──────────────────────────────────────────────────────────────


def test_the_drain_holds_a_short_the_full_rule_refuses(tmp_path):
    record = _record("Sep 19, 1st stretch: 38 seconds, Owenahincha")
    stages = _stages(tmp_path)
    check = row_place_label_check(
        lambda _p, _i: record,
        places_fn=_hits(("Owenahincha", *ON_ROAD, "place", "townland")),
        destination_fn=_no_destination,
        stage_dirs_fn=lambda _project, _sidecar: [stages],
    )
    conn = open_queue_db(tmp_path / "seo")
    try:
        delivery_id = enqueue(conn, "proj", 6, "youtube", "hash-a")
        calls = []
        result = drain_queue(
            conn,
            {"youtube": calls.append},
            now=NOW,
            place_label_problem=check,
            incidents_dir=tmp_path / "incidents",
        )
        assert calls == [] and result.held_place_label == 1 and result.attempted == 0
        row = dict(conn.execute("SELECT * FROM deliveries WHERE id=?", (delivery_id,)).fetchone())
        assert (row["status"], row["attempt_count"]) == ("queued", 0)
    finally:
        conn.close()
    (incident,) = list((tmp_path / "incidents").glob("*.json"))
    body = json.loads(incident.read_text())
    assert body["kind"] == PLACE_LABEL_HOLD_KIND and "Owenahincha" in body["detail"]


def test_one_short_is_judged_once_for_all_its_platform_rows(tmp_path):
    record = _record("Sep 19, 1st stretch: 38 seconds, Rosscarbery")
    stages = _stages(tmp_path)
    lookups = []

    def places(query):
        lookups.append(query)
        return [("Rosscarbery", *ON_ROAD, "place", "village")]

    check = row_place_label_check(
        lambda _p, _i: record,
        places_fn=places,
        destination_fn=_no_destination,
        stage_dirs_fn=lambda _project, _sidecar: [stages],
    )
    rows = [
        {"id": i, "project_name": "proj", "short_index": 6, "sidecar_path": None, "platform": p}
        for i, p in enumerate(("youtube", "instagram", "facebook"))
    ]
    assert [check(r) for r in rows] == [None, None, None]
    assert len(lookups) == 1


def test_a_lead_retitled_with_the_drive_lead_is_judged_on_its_place(tmp_path):
    """2026-12-07: 'Driving through County Cork' was read as the place, so every reel
    lead_repair re-titled was held for a place no geocoder knows."""
    record = _record("Sep 19, 1st stretch: Driving through County Cork, on a Friday")
    assert _check(record, _stages(tmp_path), lambda _q: []) is None


def test_check_place_labels_lists_what_would_be_held_and_changes_nothing(
    tmp_path, monkeypatch, capsys
):
    from gomoveshift.cli.handlers import queue_place_labels

    record = _record("Sep 19, 1st stretch: 38 seconds, Owenahincha")
    stages = _stages(tmp_path)
    seo = tmp_path / "seo"
    conn = open_queue_db(seo)
    try:
        held_id = enqueue(conn, "proj", 6, "youtube", "hash-a")
    finally:
        conn.close()
    monkeypatch.setattr(
        queue_place_labels,
        "row_place_label_check",
        lambda loader: row_place_label_check(
            lambda _p, _i: record,
            places_fn=_hits(("Owenahincha", *ON_ROAD, "place", "townland")),
            destination_fn=_no_destination,
            stage_dirs_fn=lambda _project, _sidecar: [stages],
        ),
    )
    config = SimpleNamespace(seo=SimpleNamespace(storage_path=str(seo)))
    args = SimpleNamespace(queue_action="check-place-labels", id=None, sidecar_dir=None)
    assert queue_place_labels.cmd_check_place_labels(args, config) == 0
    out = capsys.readouterr().out
    assert f"would hold delivery {held_id} (youtube, proj #6" in out and "Owenahincha" in out
    assert "checked 1 queued row(s); 1 would be held before upload" in out
    conn = open_queue_db(seo)
    try:
        row = conn.execute("SELECT status, attempt_count FROM deliveries WHERE id=?", (held_id,))
        assert tuple(row.fetchone()) == ("queued", 0)
    finally:
        conn.close()


def test_an_asset_reel_is_backed_by_the_county_its_drive_measured(tmp_path):
    """An asset reel's sidecar written before it carried the county still passes: the
    drive render's own record of the same file names it."""
    lf_dir = tmp_path / "proj" / "shorts" / "lf_01"
    lf_dir.mkdir(parents=True)
    short = lf_dir / "short_06.mp4"
    short.write_bytes(b"x")
    preview = {
        "kind": "publish_preview",
        "shorts": [{"media": {"path": str(short)}, "sampled_regions": ["County Cork"]}],
    }
    (tmp_path / "proj" / "proj_publish_preview.json").write_text(json.dumps(preview))
    record = _record("Sep 17, 1st stretch: Driving through County Cork", regions=())
    record.media.path = str(short)
    assert (
        full_place_problem(
            record, [tmp_path / "none"], places_fn=lambda _q: [], destination_fn=_no_destination
        )
        is None
    )
    record.media.path = str(lf_dir / "short_09.mp4")
    assert "can't be found" in full_place_problem(
        record, [tmp_path / "none"], places_fn=lambda _q: [], destination_fn=_no_destination
    )
