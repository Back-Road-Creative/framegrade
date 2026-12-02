"""A ``--short-county`` list that changed since the Shorts burned re-burns that day.

2026-12-02, Galley Head: ``--short-county 2025-09-20:6`` was added on resume, but a
checkpointed phase_bc never reaches the Shorts render, so two resumes re-ran only
phase_d and Short 6 kept its old burned text ("Owenahincha"). The Shorts sidecar now
records ``county_only`` per short, and a resume compares it with the saved list.
"""

from __future__ import annotations

import json

from gomoveshift.pipeline import preflight_plan
from gomoveshift.pipeline.drive_orchestrator import (
    auto_populate_per_day_completed,
    reburn_days_of_changed_short_county,
)
from gomoveshift.pipeline.drive_phases import phase_bc_day_first as bc
from gomoveshift.pipeline.ost_audit_sidecar import (
    compute_shorts_ost_audit_hash,
    format_shorts_ost_audit,
)

from _state_helpers import make_state

DAY = "2025-09-20"
OTHER = "2025-09-21"
PHASES = ["phase_a", "phase_bc_day_first", "phase_d"]


def _stages(tmp_path, entries_by_day):
    stages = tmp_path / "out" / "_stages"
    for day, entries in entries_by_day.items():
        day_dir = stages / f"day_{day}"
        (day_dir / "regular_lfs").mkdir(parents=True)
        (day_dir / "shorts").mkdir()
        (day_dir / "regular_lfs" / "lf_01.mp4").write_bytes(b"x")
        (day_dir / "shorts" / "short_01.mp4").write_bytes(b"y")
        if entries is not None:
            (stages / f"shorts_ost_audit_{day}.json").write_text(
                json.dumps({"date": day, "shorts": entries})
            )
    return stages


def _state(short_county):
    return make_state(
        short_county=short_county,
        per_day_completed={DAY: {"master_path": None}, OTHER: {"master_path": None}},
        phases_completed=list(PHASES),
    )


def _run(state, stages, tmp_path):
    resumed, completed = list(PHASES), list(PHASES)
    out = reburn_days_of_changed_short_county(
        state, resumed, completed, output_base=tmp_path / "out", stages_dir=stages
    )
    return out, completed


def _entry(rank, text, county_only=None):
    e = {"rank": rank, "ost_text": text}
    if county_only is not None:
        e["county_only"] = county_only
    return e


def test_a_short_added_to_the_list_reburns_only_its_day(tmp_path):
    # The Galley case: the sidecar predates the field, so Short 6 burned without it.
    stages = _stages(
        tmp_path,
        {
            DAY: [_entry(5, "County Cork"), _entry(6, "Owenahincha")],
            OTHER: [_entry(1, "County Cork")],
        },
    )
    state = _state([f"{DAY}:6"])
    resumed, completed = _run(state, stages, tmp_path)
    assert resumed == ["phase_a"] and completed == ["phase_a"]
    assert state.phases_completed == ["phase_a"]
    assert set(state.reburn_days) == {DAY}
    assert set(state.per_day_completed) == {OTHER}


def test_the_recovery_hook_does_not_bring_the_day_back(tmp_path):
    stages = _stages(tmp_path, {DAY: [_entry(6, "Owenahincha")]})
    state = _state([f"{DAY}:6"])
    _run(state, stages, tmp_path)
    auto_populate_per_day_completed(state, stages, fresh=False)
    assert DAY not in state.per_day_completed
    assert bc.day_needs_reburn(state, DAY) is True
    row = preflight_plan._day_row(state, stages, DAY)
    assert row.status == "RUN"


def test_a_short_burned_under_the_list_is_left_alone(tmp_path):
    stages = _stages(tmp_path, {DAY: [_entry(6, "County Cork", county_only=True)]})
    state = _state([f"{DAY}:6"])
    resumed, completed = _run(state, stages, tmp_path)
    assert resumed == PHASES and completed == PHASES
    assert not state.reburn_days
    assert set(state.per_day_completed) == {DAY, OTHER}


def test_no_list_and_no_county_burn_is_left_alone(tmp_path):
    stages = _stages(tmp_path, {DAY: [_entry(6, "Owenahincha")]})
    state = _state(None)
    resumed, _ = _run(state, stages, tmp_path)
    assert resumed == PHASES and not state.reburn_days


def test_a_short_taken_off_the_list_reburns_too(tmp_path):
    stages = _stages(tmp_path, {DAY: [_entry(6, "County Cork", county_only=True)]})
    state = _state([])
    resumed, _ = _run(state, stages, tmp_path)
    assert "phase_bc_day_first" not in resumed
    assert set(state.reburn_days) == {DAY}


def test_no_sidecar_or_an_unlisted_rank_gives_no_verdict(tmp_path):
    stages = _stages(tmp_path, {DAY: None, OTHER: [_entry(1, "County Cork")]})
    state = _state([f"{DAY}:6", f"{OTHER}:4"])
    resumed, _ = _run(state, stages, tmp_path)
    assert resumed == PHASES and not state.reburn_days


def test_the_sidecar_keeps_county_only_outside_the_hash():
    plain = format_shorts_ost_audit(DAY, [_entry(6, "County Cork")])
    marked = format_shorts_ost_audit(DAY, [_entry(6, "County Cork", county_only=True)])
    assert plain["shorts"][0]["county_only"] is False
    assert marked["shorts"][0]["county_only"] is True
    assert compute_shorts_ost_audit_hash(plain) == compute_shorts_ost_audit_hash(marked)
