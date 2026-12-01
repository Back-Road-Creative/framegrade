"""A queued post whose place label names only a country is held before upload.

Clonakilty (2026-12-01): seven YouTube Shorts queued before 0.3.199 were titled
like "Sep 19, 1st stretch: 38 seconds, Ireland", and nothing re-read the label
before the upload. ``place_label_gate`` applies the render-time bare-country
rule to the queued record; the drain holds what it names. Offline."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from gomoveshift.publishing.dispatch import drain_queue
from gomoveshift.publishing.place_label_gate import (
    PLACE_LABEL_HOLD_KIND,
    place_label_problem,
    row_place_label_check,
)
from gomoveshift.publishing.queue import enqueue, open_queue_db

NOW = "2026-12-01T15:00:00+00:00"


def _record(
    title="Sep 19, 1st stretch: 38 seconds, Clonakilty",
    regions=("County Cork",),
    bracket=None,
    youtube=True,
):
    return SimpleNamespace(
        project_name="proj",
        short_index=0,
        payloads=SimpleNamespace(
            youtube=SimpleNamespace(title=title, description="d", tags=()) if youtube else None
        ),
        sampled_regions=tuple(regions),
        sampled_roads=(),
        route_record=None,
        bracket_route=bracket,
        place_variety={},
    )


@pytest.mark.parametrize(
    "title",
    [
        "Sep 19, 1st stretch: 38 seconds, Ireland",
        "Sep 19, 2nd stretch: Ireland",
        "Sep 19, 3rd stretch: Ireland, on a Friday",
        "Sep 19, 4th stretch: Ireland in 4K",
    ],
)
def test_clonakilty_titles_naming_only_the_country_are_refused(title):
    problem = place_label_problem(_record(title=title))
    assert problem and "names only a country" in problem


@pytest.mark.parametrize(
    "title",
    [
        "Sep 19, 1st stretch: 38 seconds, Clonakilty",
        "Sep 19, 1st stretch: County Cork, on a Friday",
        "Sep 19, 1st stretch: 38 seconds on a Friday",
        "A drive along the coast of County Cork, Ireland",
    ],
)
def test_a_real_place_or_a_place_free_title_passes(title):
    assert place_label_problem(_record(title=title)) is None


def test_a_country_only_region_or_bracket_label_is_refused_on_any_platform():
    assert place_label_problem(_record(youtube=False, regions=("Ireland",)))
    assert place_label_problem(_record(youtube=False, bracket={"label": "Republic of Ireland"}))
    assert place_label_problem(_record(youtube=False)) is None


def test_an_unreadable_record_is_left_to_the_handler():
    def boom(project, idx):
        raise OSError("sidecar gone")

    assert row_place_label_check(boom)({"id": 1, "project_name": "p", "short_index": 0}) is None


@pytest.fixture
def conn(tmp_path):
    c = open_queue_db(tmp_path / "seo")
    try:
        yield c
    finally:
        c.close()


@pytest.mark.parametrize("platform", ["youtube", "facebook", "instagram"])
def test_the_drain_holds_the_row_untouched_and_raises_one_incident(conn, tmp_path, platform):
    delivery_id = enqueue(conn, "proj", 0, platform, "hash-a")
    calls = []
    check = row_place_label_check(
        lambda p, i: _record(title="Sep 19, 1st stretch: 38 seconds, Ireland")
    )

    for _ in range(2):
        result = drain_queue(
            conn,
            {platform: calls.append},
            now=NOW,
            place_label_problem=check,
            incidents_dir=tmp_path / "incidents",
        )
        assert result.held_place_label == 1
        assert result.attempted == 0

    assert calls == []
    row = dict(conn.execute("SELECT * FROM deliveries WHERE id=?", (delivery_id,)).fetchone())
    assert (row["status"], row["lease_owner"], row["attempt_count"]) == ("queued", None, 0)
    incidents = list((tmp_path / "incidents").glob("*.json"))
    assert len(incidents) == 1
    body = json.loads(incidents[0].read_text())
    assert body["kind"] == PLACE_LABEL_HOLD_KIND
    assert "Ireland" in body["detail"]


def test_a_good_label_drains_normally(conn, tmp_path):
    enqueue(conn, "proj", 0, "youtube", "hash-a")
    calls = []
    result = drain_queue(
        conn,
        {"youtube": calls.append},
        now=NOW,
        place_label_problem=row_place_label_check(lambda p, i: _record()),
        incidents_dir=tmp_path / "incidents",
    )
    assert result.held_place_label == 0
    assert len(calls) == 1


def test_a_failing_check_holds_closed(conn, tmp_path):
    enqueue(conn, "proj", 0, "youtube", "hash-a")

    def broken(row):
        raise RuntimeError("bad")

    result = drain_queue(
        conn,
        {"youtube": lambda r: None},
        now=NOW,
        place_label_problem=broken,
        incidents_dir=tmp_path / "incidents",
    )
    assert result.held_place_label == 1
