"""A ``--shorts-target`` that changed since a day planned its Shorts re-plans that day.

2026-12-02, Galley Head: the day planned 2 Shorts under the brand cap of one per
drive (``shorts_target_in_force`` 1). A resume with ``--shorts-target 7`` to get
the 14 Shorts back skipped the checkpointed phase_bc, so the planner never saw
the flag and the run ended with 2 Shorts again. A completed day now records the
``--shorts-target`` it planned under, and a resume whose flag differs sends that
day back to phase_bc (the master and long-forms are reused).
"""

from __future__ import annotations

from types import SimpleNamespace

from gomoveshift.pipeline.drive_orchestrator import replan_days_of_changed_shorts_target
from gomoveshift.pipeline.drive_phases import phase_bc_day_first as bc
from gomoveshift.pipeline.drive_phases.phase_bc_day_first import _record_day_and_save

from _state_helpers import make_state

DAY = "2025-09-20"
OTHER = "2025-09-21"
PHASES = ["phase_a", "phase_bc_day_first", "phase_d"]


def _state(shorts_target, day_entry, other_entry=None):
    return make_state(
        shorts_target=shorts_target,
        per_day_completed={
            DAY: {"master_path": None, **day_entry},
            OTHER: {"master_path": None, **(other_entry or {})},
        },
        phases_completed=list(PHASES),
    )


def _run(state):
    resumed, completed = list(PHASES), list(PHASES)
    out = replan_days_of_changed_shorts_target(state, resumed, completed)
    return out, completed


def test_a_day_capped_below_a_new_flag_is_planned_again(tmp_path):
    # The Galley case: a legacy record (no flag key) planned 1 per LF under the cap.
    state = _state(
        7,
        {"shorts_target_in_force": 1, "shorts_expected": 2},
        {"shorts_target_in_force": 7, "shorts_expected": 14},
    )
    resumed, completed = _run(state)
    assert resumed == ["phase_a"] and completed == ["phase_a"]
    assert state.phases_completed == ["phase_a"]
    assert set(state.reburn_days) == {DAY}
    assert set(state.per_day_completed) == {OTHER}
    assert bc.day_needs_reburn(state, DAY) is True


def test_a_day_planned_under_the_same_flag_is_left_alone():
    # Waypost decided 5, so the flag 7 planned 5: recorded flag matches, no loop.
    state = _state(7, {"shorts_target_in_force": 5, "shorts_target_flag": 7})
    resumed, completed = _run(state)
    assert resumed == PHASES and completed == PHASES
    assert not state.reburn_days
    assert set(state.per_day_completed) == {DAY, OTHER}


def test_a_day_planned_under_another_flag_is_planned_again():
    state = _state(7, {"shorts_target_in_force": 3, "shorts_target_flag": 3})
    resumed, _ = _run(state)
    assert "phase_bc_day_first" not in resumed
    assert set(state.reburn_days) == {DAY}


def test_no_flag_never_replans():
    # Dropping the flag (a heal relaunch without it) must not undo a re-plan.
    state = _state(None, {"shorts_target_in_force": 7, "shorts_target_flag": 7})
    resumed, _ = _run(state)
    assert resumed == PHASES and not state.reburn_days


def test_a_legacy_record_at_the_flag_or_with_no_target_is_left_alone():
    state = _state(7, {"shorts_target_in_force": 7}, {})
    resumed, _ = _run(state)
    assert resumed == PHASES and not state.reburn_days


def test_the_day_record_keeps_the_flag_it_planned_under(tmp_path):
    master = tmp_path / "day_master.mp4"
    master.write_bytes(b"x")
    artifacts = SimpleNamespace(
        date=DAY,
        master_path=master,
        master_record=None,
        planned_shorts_count=14,
        shorts_target_in_force=7,
    )
    state = SimpleNamespace(per_day_completed={}, shorts_target=7)
    _record_day_and_save(artifacts, state, state_save_fn=None)
    assert state.per_day_completed[DAY]["shorts_target_flag"] == 7

    state = SimpleNamespace(per_day_completed={})
    _record_day_and_save(artifacts, state, state_save_fn=None)
    assert state.per_day_completed[DAY]["shorts_target_flag"] is None
