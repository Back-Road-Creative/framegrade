# ruff: noqa: F811  (fixtures are imported from the adapter test module)
"""A Short refused or held as near-identical never sits silently (owner, 2026-12-05).

2026-12-03: the Short of a Sunday long-form was refused at enqueue as
``near_duplicate_text_refused`` and nothing ran it again. Now enqueue and the drain sweep
first give it a distinct stamped text from its own facts (``youtube_text_heal``), and a
refusal or hold that remains runs once more, through its normal path, when a new release
runs (``refusal_rerun``); a second refusal keeps its one alert. Synthetic data.
"""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace

import pytest
from test_cli_enqueue_plan import _media_for, _sidecar
from test_youtube_distinct_texts import _isolated, _reviewable  # noqa: F401

from gomoveshift.health.store import load_all
from gomoveshift.publishing import refusal_rerun, youtube_distinct, youtube_text_heal
from gomoveshift.publishing.enqueue_from_plan import enqueue_from_plan_sidecar
from gomoveshift.publishing.queue import enqueue, find_delivery, open_queue_db, transition
from gomoveshift.publishing.youtube_distinct import HOLD_ERROR_CLASS, near_identical, sent_texts

KEY = "near_duplicate_text_refused"


@pytest.fixture
def conn(tmp_path):
    c = open_queue_db(tmp_path / "seo")
    yield c
    c.close()


@pytest.fixture
def no_heal(monkeypatch):
    """The code before this change: no distinct text is ever built."""
    monkeypatch.setattr(youtube_text_heal, "candidates", lambda record, ordinal: [])


@pytest.fixture
def v1(monkeypatch):
    monkeypatch.setattr(refusal_rerun, "code_version", lambda: "v1")


def _plan(tmp_path, name, *records):
    out = tmp_path / name
    out.mkdir()
    return _sidecar(out, *records)


def _live(conn, tmp_path, title, *, status="published", project="other-drive"):
    """A row already on the channel (or queued), from its own sidecar."""
    record = dataclasses.replace(_reviewable(title), project_name=project, short_index=1)
    path = _plan(tmp_path, project, record)
    row = enqueue(conn, project, 1, "youtube", "h", sidecar_path=str(path))
    if status == "published":
        transition(
            conn, row, "queued", "published",
            platform_upload_id="OLDVID", published_at_source="platform_confirmed",
        )  # fmt: skip
    return row


def _sunday_short(tmp_path, title="Driving through County Kerry"):
    """The Sunday long-form's Short: reviewable, its own media, the same place. Its title
    leads with the drive, never the place alone (owner, 2026-12-06)."""
    record = dataclasses.replace(
        _reviewable(title), project_name="sunday-drive", short_index=2, media=_media_for(2)
    )
    return _plan(tmp_path, "sunday", record)


def _title(sidecar):
    (short,) = json.loads(sidecar.read_text())["shorts"]
    return short["payloads"]["youtube"]["title"]


def _incidents(tmp_path):
    return [r for r in load_all(tmp_path / "incidents")[0] if r["kind"] == KEY]


def _check(tmp_path, pushed):
    from gomoveshift.health import run_check

    jobs = tmp_path / "jobs"
    jobs.mkdir(exist_ok=True)
    return run_check(
        SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path / "seo"))),
        incidents_dir=tmp_path / "incidents",
        jobs_dir=jobs,
        code_root=tmp_path,
        notify_fn=lambda event, payload, text: pushed.append((event, text)) or True,
    )


# --- the rule itself is untouched ---------------------------------------------


def test_the_distinctness_rule_is_unchanged():
    assert (youtube_distinct.RATIO, youtube_distinct.MIN_RATIO_WORDS) == (0.9, 10)
    assert near_identical("County Kerry", "County Kerry 🚗")
    assert not near_identical("County Kerry", "Aug 20, 1st stretch: County Kerry")


# --- heal at enqueue ------------------------------------------------------------


def test_a_refused_short_heals_from_its_own_facts_and_enqueues(conn, tmp_path):
    _live(conn, tmp_path, "Driving through County Kerry 🚗")
    sidecar = _sunday_short(tmp_path)
    result = enqueue_from_plan_sidecar(conn, sidecar)
    assert result.refused == ()
    assert [e[:3] for e in result.enqueued] == [("sunday-drive", 2, "youtube")]
    # The generator's stamp, from the Short's own day and its place in it.
    assert _title(sidecar) == "Aug 20, 1st stretch: Driving through County Kerry"
    row = find_delivery(conn, "sunday-drive", 2, "youtube")
    assert row["content_title_key"] == "aug 20, 1st stretch: driving through county kerry"
    title, description = sent_texts(_reviewable(_title(sidecar)))
    assert not near_identical(title, "Driving through County Kerry 🚗")
    assert description == "Drive through County Kerry, Aug 20, 1st stretch"
    assert _incidents(tmp_path) == []


def test_a_short_that_cannot_heal_is_refused_and_alerted_exactly_once(conn, tmp_path, v1):
    _live(conn, tmp_path, "Driving through County Kerry 🚗")
    # Another drive filmed that day already went out under the same stamp, so every
    # stamped text the Short's facts allow shares its first three words with it.
    _live(
        conn, tmp_path, "Aug 20, 1st stretch: Driving through County Kerry", project="third-drive"
    )
    sidecar = _sunday_short(tmp_path)
    before = sidecar.read_bytes()
    result = enqueue_from_plan_sidecar(conn, sidecar)
    assert [r[1] for r in result.refused] == [2] and result.enqueued == ()
    assert sidecar.read_bytes() == before  # nothing written for a heal that did not pass
    (incident,) = _incidents(tmp_path)
    assert incident["code_version"] == "v1"
    pushed = []
    _check(tmp_path, pushed)
    _check(tmp_path, pushed)
    assert [e for e, t in pushed if "Short 2 of sunday-drive" in t] == ["health_short_not_queued"]

    # A new release runs it once; refused again for the same reason, its alert stands.
    (rerun,) = refusal_rerun.rerun_refusals(conn, version="v2")
    assert rerun.outcome == "still_refused" and rerun.reason == incident["reason"]
    assert refusal_rerun.rerun_refusals(conn, version="v2") == []
    _check(tmp_path, pushed)
    assert len([t for _, t in pushed if "Short 2 of sunday-drive" in t]) == 1
    (again,) = _incidents(tmp_path)
    assert again["pushed"] and not again["resolved_at"]


# --- once per release -----------------------------------------------------------


def test_a_refused_short_reruns_after_a_version_change_and_queues(conn, tmp_path, monkeypatch, v1):
    _live(conn, tmp_path, "Driving through County Kerry 🚗")
    sidecar = _sunday_short(tmp_path)
    with monkeypatch.context() as old_code:
        old_code.setattr(youtube_text_heal, "candidates", lambda record, ordinal: [])
        refused = enqueue_from_plan_sidecar(conn, sidecar)
        assert [r[1] for r in refused.refused] == [2]
        # Same release: never run again, however many ticks.
        assert refusal_rerun.rerun_refusals(conn) == []
        assert refusal_rerun.rerun_refusals(conn) == []
    assert find_delivery(conn, "sunday-drive", 2, "youtube") is None

    (rerun,) = refusal_rerun.rerun_refusals(conn, version="v2")
    assert rerun.outcome == "queued"
    row = find_delivery(conn, "sunday-drive", 2, "youtube")
    assert row["status"] == "queued" and row["scheduled_at"]
    assert _title(sidecar) == "Aug 20, 1st stretch: Driving through County Kerry"
    (incident,) = _incidents(tmp_path)
    assert incident["resolved_at"] and "v2" in incident["resolution_reason"]
    assert refusal_rerun.rerun_refusals(conn, version="v2") == []
    assert refusal_rerun.rerun_refusals(conn, version="v3") == []  # resolved: nothing left


def test_a_refusal_from_before_this_change_runs_once(conn, tmp_path, no_heal, v1):
    _live(conn, tmp_path, "Driving through County Kerry 🚗")
    enqueue_from_plan_sidecar(conn, _sunday_short(tmp_path))
    conn.execute(f"DROP TABLE {refusal_rerun.TABLE}")  # refused by code that kept no record
    (rerun,) = refusal_rerun.rerun_refusals(conn)
    assert rerun.outcome == "still_refused"
    assert refusal_rerun.rerun_refusals(conn) == []


def test_the_owners_reject_and_a_closed_incident_never_rerun(conn, tmp_path, no_heal, v1):
    _live(conn, tmp_path, "Driving through County Kerry 🚗")
    enqueue_from_plan_sidecar(conn, _sunday_short(tmp_path))
    # The owner rejected the Short (on another platform's row, the same Short).
    rejected = enqueue(conn, "sunday-drive", 2, "facebook", "HASH1")
    transition(conn, rejected, "queued", "cancelled", error_detail="rejected by owner")
    (rerun,) = refusal_rerun.rerun_refusals(conn, version="v2")
    assert rerun.outcome == "skipped"
    assert find_delivery(conn, "sunday-drive", 2, "youtube") is None

    # A refusal a person closed is their decision: never run again.
    from gomoveshift.health.store import write_row

    conn.execute("DELETE FROM deliveries WHERE id=?", (rejected,))
    (incident,) = _incidents(tmp_path)
    write_row(tmp_path / "incidents", {**incident, "resolved_at": "2026-12-05T00:00:00+00:00"})
    assert refusal_rerun.rerun_refusals(conn, version="v3") == []
    assert find_delivery(conn, "sunday-drive", 2, "youtube") is None


# --- held rows --------------------------------------------------------------------


def _queued_collision(conn, tmp_path):
    """A row queued straight through the queue (as before the enqueue guard) that
    says the same place as a queued row with an earlier slot."""
    _live(conn, tmp_path, "Driving through County Kerry", status="queued")
    sidecar = _sunday_short(tmp_path, "Driving through County Kerry 🚗")
    return sidecar, enqueue(conn, "sunday-drive", 2, "youtube", "h", sidecar_path=str(sidecar))


def test_the_drain_sweep_heals_a_collision_instead_of_holding_it(conn, tmp_path):
    sidecar, late = _queued_collision(conn, tmp_path)
    assert youtube_distinct.hold_near_duplicate_rows(conn) == []
    row = conn.execute("SELECT * FROM deliveries WHERE id=?", (late,)).fetchone()
    assert row["status"] == "queued" and row["error_class"] is None
    assert _title(sidecar) == "Aug 20, 1st stretch: Driving through County Kerry 🚗"
    assert row["content_title_key"] == "aug 20, 1st stretch: driving through county kerry 🚗"


def test_a_held_row_is_released_once_after_a_new_release(conn, tmp_path, monkeypatch, v1):
    sidecar, late = _queued_collision(conn, tmp_path)
    with monkeypatch.context() as old_code:
        old_code.setattr(youtube_text_heal, "candidates", lambda record, ordinal: [])
        assert youtube_distinct.hold_near_duplicate_rows(conn) == [late]
        assert refusal_rerun.rerun_refusals(conn) == []  # judged on this release already
    (rerun,) = refusal_rerun.rerun_refusals(conn, version="v2")
    assert (rerun.key, rerun.outcome) == (refusal_rerun.hold_key(late), "healed")
    row = conn.execute("SELECT * FROM deliveries WHERE id=?", (late,)).fetchone()
    assert row["status"] == "queued" and row["error_class"] is None
    assert _title(sidecar) == "Aug 20, 1st stretch: Driving through County Kerry 🚗"


def test_a_held_row_that_still_collides_stays_held_and_runs_once(conn, tmp_path, no_heal, v1):
    _, late = _queued_collision(conn, tmp_path)
    assert youtube_distinct.hold_near_duplicate_rows(conn) == [late]
    (rerun,) = refusal_rerun.rerun_refusals(conn, version="v2")
    assert rerun.outcome == "still_refused" and "near_duplicate:youtube" in rerun.reason
    assert refusal_rerun.rerun_refusals(conn, version="v2") == []
    row = conn.execute("SELECT * FROM deliveries WHERE id=?", (late,)).fetchone()
    assert (row["status"], row["error_class"]) == ("needs_operator", HOLD_ERROR_CLASS)


def test_a_parked_row_for_another_reason_is_never_released(conn, tmp_path, v1):
    sidecar = _sunday_short(tmp_path, "Aug 20, 1st stretch: Driving through County Kerry")
    row = enqueue(conn, "sunday-drive", 2, "youtube", "h", sidecar_path=str(sidecar))
    transition(conn, row, "queued", "needs_operator", error_class="InterruptedAttempt")
    assert refusal_rerun.rerun_refusals(conn, version="v2") == []
    assert find_delivery(conn, "sunday-drive", 2, "youtube")["status"] == "needs_operator"


# --- two drives filmed one day (#850's descriptions) -------------------------------


def _cork(project, parent, index):
    """Short 1 of one of two drives filmed Sep 19 in County Cork, both titled with the
    same stamp and place (each drive numbers its own Shorts)."""
    from datetime import datetime, timezone

    from gomoveshift.pipeline.route_claims import RouteEvidence, _Bin

    route = RouteEvidence(
        retained_seconds=60.0, gaps=[], places=[], unsettled_seconds=0.0,
        bins=[_Bin(60.0, "County Cork", "Munster", None)], boundary_proofs={}, windows_key="k",
    ).record()  # fmt: skip
    record = _reviewable("Sep 19, 1st stretch: Driving through County Cork")
    return dataclasses.replace(
        record,
        project_name=project,
        short_index=1,
        media=_media_for(index),
        recording_date="2025-09-19",
        sampled_regions=("County Cork",),
        parent_lf_video_id=parent,
        parent_lf_publish_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        route_record=route,
    )


def test_a_same_day_twin_heals_with_its_own_weekday(conn, tmp_path):
    old_head = _cork("ireland-2025-09-19-old-head", "aB3_dE-fG1h", 7)
    row = enqueue(
        conn, old_head.project_name, 1, "youtube", "h",
        sidecar_path=str(_plan(tmp_path, "old-head", old_head)),
    )  # fmt: skip
    transition(
        conn, row, "queued", "published",
        platform_upload_id="OLDVID", published_at_source="platform_confirmed",
    )  # fmt: skip
    sidecar = _plan(tmp_path, "clon", _cork("ireland-2025-09-19-clonakilty", "zY9_xW-vU2t", 8))
    result = enqueue_from_plan_sidecar(conn, sidecar)
    assert result.refused == () and len(result.enqueued) == 1
    # The stamp is kept (it is this drive's own); the body takes the recording weekday,
    # which the description now carries too.
    assert _title(sidecar) == "Sep 19, 1st stretch: Driving through County Cork, on a Friday"


def test_the_drain_pass_runs_the_rerun_and_prints_each_item(
    conn, tmp_path, monkeypatch, capsys, v1
):
    from gomoveshift.cli.handlers import dispatch_queue

    _live(conn, tmp_path, "Driving through County Kerry 🚗")
    with monkeypatch.context() as old_code:
        old_code.setattr(youtube_text_heal, "candidates", lambda record, ordinal: [])
        enqueue_from_plan_sidecar(conn, _sunday_short(tmp_path))
    monkeypatch.setattr(refusal_rerun, "code_version", lambda: "v2")
    dispatch_queue._run_refusal_rerun(conn)
    dispatch_queue._run_refusal_rerun(conn)
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("REFUSAL_RERUN")]
    assert lines == ["REFUSAL_RERUN refused:sunday-drive:2 queued: youtube#2"]
