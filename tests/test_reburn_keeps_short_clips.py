"""A day sent back to the burn keeps the Short clips it burned.

2026-12-02, Galley Head 2025-09-20: one ``--short-county`` change re-ran the day's
Shorts step, which planned the day afresh under the one-Short-per-drive brand cap
added after it burned, deleted the 14 approved Shorts and rendered 2. A re-burn
changes text only, so it now burns the same windows, with the same ranks.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch

import test_day_pipeline as tdp

from gomoveshift.pipeline import day_pipeline
from gomoveshift.pipeline.drive_orchestrator import keep_burned_short_windows_for_reburn
from gomoveshift.pipeline.drive_phases import phase_bc_day_first as bc
from gomoveshift.pipeline.drive_state_model import PipelineState

from _state_helpers import make_state

DAY = "2025-09-20"
OTHER = "2025-09-21"


def _entry(rank, start, lf=1):
    return {
        "rank": rank,
        "parent_lf_index": lf,
        "ost_text": "County Cork",
        "start_sec": float(start),
        "end_sec": float(start) + 38.0,
    }


def _sidecar(stages, day, entries):
    stages.mkdir(parents=True, exist_ok=True)
    (stages / f"shorts_ost_audit_{day}.json").write_text(
        json.dumps({"date": day, "shorts": entries})
    )


def _windows(*ranks_starts, lf=1):
    return [
        {"rank": r, "start_sec": float(s), "end_sec": float(s) + 38.0, "parent_lf_index": lf}
        for r, s in ranks_starts
    ]


# ── the resume records the burned windows ──────────────────────────────────


def test_a_reburn_day_records_the_windows_it_burned(tmp_path):
    stages = tmp_path / "out" / "_stages"
    _sidecar(stages, DAY, [_entry(2, 900), _entry(1, 100), _entry(6, 2400, lf=2)])
    _sidecar(stages, OTHER, [_entry(1, 50)])
    state = make_state(reburn_days={DAY: "--short-county changed on resume"})
    assert (
        keep_burned_short_windows_for_reburn(state, output_base=tmp_path / "out", stages_dir=stages)
        == 1
    )
    assert [w["rank"] for w in state.reburn_short_windows[DAY]] == [1, 2, 6]
    assert state.reburn_short_windows[DAY][2] == {
        "rank": 6,
        "start_sec": 2400.0,
        "end_sec": 2438.0,
        "parent_lf_index": 2,
    }
    assert OTHER not in state.reburn_short_windows


def test_a_recorded_day_is_not_overwritten_by_the_rewritten_sidecar(tmp_path):
    """The re-run rewrites the sidecar; a crash-resume must keep the first copy."""
    stages = tmp_path / "out" / "_stages"
    _sidecar(stages, DAY, [_entry(1, 100)])
    first = _windows((1, 100), (2, 900), (3, 1700))
    state = make_state(reburn_days={DAY: "x"}, reburn_short_windows={DAY: first})
    assert (
        keep_burned_short_windows_for_reburn(state, output_base=tmp_path / "out", stages_dir=stages)
        == 0
    )
    assert state.reburn_short_windows[DAY] == first


def test_no_reburn_or_an_unusable_sidecar_records_nothing(tmp_path):
    stages = tmp_path / "out" / "_stages"
    _sidecar(stages, DAY, [_entry(1, 100), {"rank": 2, "start_sec": 5.0}])
    state = make_state(reburn_days={DAY: "x"})
    assert (
        keep_burned_short_windows_for_reburn(state, output_base=tmp_path / "out", stages_dir=stages)
        == 0
    )
    assert not state.reburn_short_windows
    state = make_state()
    _sidecar(stages, DAY, [_entry(1, 100)])
    assert (
        keep_burned_short_windows_for_reburn(state, output_base=tmp_path / "out", stages_dir=stages)
        == 0
    )


def test_the_windows_survive_a_state_round_trip():
    state = make_state(reburn_days={DAY: "x"}, reburn_short_windows={DAY: _windows((1, 100))})
    again = PipelineState.from_dict(json.loads(json.dumps(state.to_dict(), default=str)))
    assert again.reburn_short_windows == {DAY: _windows((1, 100))}


def test_only_a_really_finished_day_drops_its_windows(tmp_path):
    state = make_state(
        reburn_days={DAY: "x", OTHER: "y"},
        reburn_short_windows={DAY: _windows((1, 100)), OTHER: _windows((1, 50))},
    )
    crashed = SimpleNamespace(date=DAY, master_path=None, regular_lf_paths=[], short_paths=[])
    bc._record_day_and_save(crashed, state, None)
    assert DAY in state.reburn_short_windows
    master = tmp_path / "master.mp4"
    master.write_bytes(b"m")
    done = SimpleNamespace(date=DAY, master_path=master, regular_lf_paths=[], short_paths=[])
    bc._record_day_and_save(done, state, None)
    assert set(state.reburn_short_windows) == {OTHER}


# ── the day burns those windows instead of a new plan ─────────────────────


def test_kept_ranges_carry_the_burned_ranks():
    state = make_state(
        reburn_days={DAY: "x"}, reburn_short_windows={DAY: _windows((6, 2400), (1, 100))}
    )
    kept = day_pipeline._reburn_kept_short_ranges(state, DAY, None)
    assert [(r.rank, r.start_sec, r.end_sec) for r in kept] == [
        (1, 100.0, 138.0),
        (6, 2400.0, 2438.0),
    ]


def test_no_reburn_mark_or_another_explicit_count_plans_anew():
    windows = {DAY: _windows((1, 100), (2, 900), (3, 1700))}
    assert (
        day_pipeline._reburn_kept_short_ranges(make_state(reburn_short_windows=windows), DAY, None)
        is None
    )
    marked = make_state(reburn_days={DAY: "x"}, reburn_short_windows=windows)
    assert day_pipeline._reburn_kept_short_ranges(marked, DAY, 2) is None
    assert day_pipeline._reburn_kept_short_ranges(marked, DAY, 7) is None
    assert len(day_pipeline._reburn_kept_short_ranges(marked, DAY, 3)) == 3
    assert day_pipeline._reburn_kept_short_ranges(None, DAY, None) is None


def test_a_day_sent_back_for_a_new_shorts_target_plans_anew():
    """Galley Head, 2026-12-02: 2 Shorts under the brand cap, then a resume with
    ``--shorts-target 7`` to get 14 back must not keep the 2."""
    state = make_state(
        reburn_days={DAY: "--shorts-target changed on resume"},
        reburn_short_windows={DAY: _windows((1, 100), (2, 2400), lf=1)},
    )
    assert day_pipeline._reburn_kept_short_ranges(state, DAY, 7) is None
    assert day_pipeline._reburn_kept_short_ranges(state, DAY, None) is None


def _run_capped_day(tmp_path, state):
    """The brand-cap harness (per_location_cap 5) with the Shorts render captured."""
    from gomoveshift.config import DriveConfig

    rendered: dict = {}

    def _fake_render(**kwargs):
        rendered["ranges"] = list(kwargs["short_ranges"])
        return [], [], []

    harness = tdp.TestShortsTargetBrandPolicyCap()
    lf_plans = [tdp._make_lf_plan(1, [tdp._make_seg(0, 100, 200)], [])]
    with patch.object(day_pipeline, "_render_day_shorts", side_effect=_fake_render):
        planned = harness._run(tmp_path, DriveConfig(shorts_min_gap_sec=60.0), lf_plans, state)
    return planned, rendered


def test_a_reburn_day_burns_its_burned_clips_past_the_brand_cap(tmp_path):
    windows = _windows(*[(r, 100 + 200 * (r - 1)) for r in range(1, 8)])
    state = make_state(
        ost_audit_confirmed=True,
        allow_short_count=True,
        reburn_days={"2026-02-20": "--short-county changed on resume"},
        reburn_short_windows={"2026-02-20": windows},
    )
    planned, rendered = _run_capped_day(tmp_path, state)
    assert "target_count" not in planned, "a re-burn must not plan new Shorts"
    assert [r.rank for r in rendered["ranges"]] == list(range(1, 8))
    assert [r.start_sec for r in rendered["ranges"]] == [w["start_sec"] for w in windows]


def test_a_day_that_is_not_reburning_still_plans_under_the_cap(tmp_path):
    state = make_state(ost_audit_confirmed=True, allow_short_count=True)
    planned, rendered = _run_capped_day(tmp_path, state)
    assert planned["target_count"] == 5
    assert rendered["ranges"] == []
