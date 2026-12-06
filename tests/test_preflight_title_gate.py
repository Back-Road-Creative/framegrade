"""Pre-drive title gate: a drive whose long-form title is a bare country, or duplicates a
live channel video, is refused before Phase A (no scoring, no calibration encode)."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from gomoveshift.config import Config
from gomoveshift.pipeline import orchestrator_preflight as op
from gomoveshift.pipeline.longform_metadata import assemble_final_title
from gomoveshift.publishing.title_kit import build_title_kit

#: The kit the drive passes in (``DrivePipelineOrchestrator``): the gate reaches
#: ``ensure_unique_titles`` through it, never by importing ``title_builder``.
KIT = build_title_kit()

KERRY = {"county": "County Kerry", "state": None, "country": "Ireland"}
CORK = {"county": "County Cork", "state": None, "country": "Ireland"}


def _live(label: str, video_id: str = "A0mFk7bPND4") -> dict:
    return {assemble_final_title(label).strip().lower(): video_id}


def _bracket(before, after, level, label, gap_h=10.0):
    return {
        "label": label,
        "level": level,
        "gap_h": gap_h,
        "before": {"lat": 1.0, "lon": 1.0, "ts": 0.0, "source": "a.gpx", "time": "t0"},
        "after": {"lat": 1.0, "lon": 1.0, "ts": 1.0, "source": "b.gpx", "time": "t1"},
        "before_place": before,
        "after_place": after,
    }


def _state(**over):
    fields = {
        "per_lf_overrides": {},
        "bracket_gpx": [],
        "bracket_route": None,
        "source_dir": "/src/ireland-2025-09-16-kerry-to-cork",
        "youtube_upload": True,
    }
    fields.update(over)
    return SimpleNamespace(**fields)


def test_bare_country_override_is_refused_before_phase_a():
    blockers = op.title_gate_blockers(
        _state(per_lf_overrides={1: "Ireland"}), live_titles={}, title_kit=KIT
    )

    assert len(blockers) == 1
    name, why = blockers[0]
    assert name == "title"
    assert "Ireland" in why and "country" in why


def test_override_duplicating_a_live_video_names_the_clash():
    state = _state(per_lf_overrides={1: "County Kerry, Ireland"})

    blockers = op.title_gate_blockers(
        state, live_titles=_live("County Kerry, Ireland"), title_kit=KIT
    )

    assert len(blockers) == 1
    assert "A0mFk7bPND4" in blockers[0][1]
    assert "County Kerry, Ireland" in blockers[0][1]


def test_unique_county_label_passes():
    state = _state(per_lf_overrides={1: "County Kerry, Ireland"})

    assert (
        op.title_gate_blockers(state, live_titles=_live("Somewhere Else, Ireland"), title_kit=KIT)
        == []
    )


def test_stale_country_level_bracket_record_is_refused():
    """A checkpointed country-level record ('Ireland') whose fixes agree only on the
    country (one end has no county) earns no label under today's rules: refuse it up front."""
    no_county = {"county": None, "state": None, "country": "Ireland"}
    record = _bracket(KERRY, no_county, "country", "Ireland", gap_h=41.562)
    state = _state(
        per_lf_overrides={1: "Ireland"}, bracket_gpx=["a.gpx", "b.gpx"], bracket_route=record
    )

    blockers = op.title_gate_blockers(state, live_titles=_live("Ireland"), title_kit=KIT)

    assert len(blockers) == 1
    assert blockers[0][0] == "title"
    assert "bracket" in blockers[0][1]


def test_stale_kerry_to_cork_record_is_relabelled_as_the_county_leg():
    """The kerry-to-cork checkpoint holds a country-level record ('Ireland'); today's rules
    re-judge it as the two-county leg, so the gate checks that label, never the stale one."""
    record = _bracket(KERRY, CORK, "country", "Ireland", gap_h=41.562)
    state = _state(
        per_lf_overrides={1: "Ireland"}, bracket_gpx=["a.gpx", "b.gpx"], bracket_route=record
    )

    assert op.title_gate_blockers(state, live_titles=_live("Ireland"), title_kit=KIT) == []
    clash = op.title_gate_blockers(
        state, live_titles=_live("County Kerry to County Cork"), title_kit=KIT
    )
    assert len(clash) == 1
    assert "County Kerry to County Cork" in clash[0][1]


def test_bracket_record_label_is_checked_not_the_stale_override():
    record = _bracket(CORK, CORK, "county", "County Cork, Ireland")
    state = _state(
        per_lf_overrides={1: "Ireland"}, bracket_gpx=["a.gpx", "b.gpx"], bracket_route=record
    )

    assert op.title_gate_blockers(state, live_titles={}, title_kit=KIT) == []
    blockers = op.title_gate_blockers(
        state, live_titles=_live("County Cork, Ireland"), title_kit=KIT
    )
    assert len(blockers) == 1 and "A0mFk7bPND4" in blockers[0][1]


def test_state_without_labels_or_a_mock_state_is_a_no_op():
    assert op.title_gate_blockers(_state(), live_titles={}) == []
    assert op.title_gate_blockers(MagicMock(), live_titles={}) == []


def test_run_preflight_and_prompt_stops_the_drive_on_a_title_blocker(tmp_path, monkeypatch):
    monkeypatch.setattr(op, "day_under_part_min_message", lambda *a, **k: None)
    monkeypatch.setattr(op, "print_plan", lambda *a, **k: None)
    monkeypatch.setattr(op, "run_preflight", MagicMock())
    monkeypatch.setattr(op, "_calibration_for_plan", MagicMock())
    monkeypatch.setattr("gomoveshift.pipeline.preflight.cleanup_stale_staging", MagicMock())
    monkeypatch.setattr(
        op, "_live_titles_for_gate", lambda: _live("County Kerry, Ireland"), raising=False
    )
    state = _state(per_lf_overrides={1: "County Kerry, Ireland"}, phases_completed=[])

    res = op.run_preflight_and_prompt(
        state=state,
        stages_dir=tmp_path,
        dry_run=False,
        force=True,
        source_dir=tmp_path,
        project_dir=tmp_path,
        start_time=0.0,
        stages_completed=[],
        config=Config(),
        emit_summary=MagicMock(),
        title_kit=KIT,
    )

    assert res is not None and res.success is False
    assert "A0mFk7bPND4" in res.errors[0]
    op._calibration_for_plan.assert_not_called()


def test_clash_with_another_drives_video_is_dated_not_refused(monkeypatch):
    """Phase B+C dates a clash with a different drive's live video; the gate must not refuse
    what Phase B+C would accept."""
    from gomoveshift.pipeline import longform_metadata

    monkeypatch.setattr(
        longform_metadata, "ledger_video_projects", lambda: {"A0mFk7bPND4": "some-other-drive"}
    )
    state = _state(per_lf_overrides={1: "County Kerry, Ireland"}, episode_dates=["2025-09-16"])

    assert (
        op.title_gate_blockers(state, live_titles=_live("County Kerry, Ireland"), title_kit=KIT)
        == []
    )


def test_a_label_to_check_with_no_title_kit_fails_loudly():
    """The engine never imports ``title_builder``: with no kit there is no duplicate
    check, so the gate refuses to run rather than pass the title unchecked."""
    state = _state(per_lf_overrides={1: "County Kerry, Ireland"})

    with pytest.raises(RuntimeError, match="no title kit was injected"):
        op.title_gate_blockers(state, live_titles={})
