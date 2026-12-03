"""SHORTS-CONTRACT gate.

The target is a maximum: a plan with fewer shorts (quality bar, gap, per-LF
window) is valid and the planned count becomes the contract. A short that was
planned but is missing after render (or on resume) must still hard-fail.
``--allow-short-count`` is the only escape.
"""

import pytest

from gomoveshift.pipeline.day_pipeline import DayArtifacts, _enforce_shorts_contract


class TestEnforceShortsContract:
    def test_shortfall_raises(self):
        with pytest.raises(RuntimeError, match="SHORTS-CONTRACT: rendered 2 < required 3"):
            _enforce_shorts_contract(2, 3, "2026-06-01", False, stage="rendered")

    def test_rendered_below_planned_still_raises_when_plan_was_quality_limited(self):
        # The plan returned 3 of a target of 14; one of the 3 then fails to render.
        planned = 3
        with pytest.raises(RuntimeError, match="SHORTS-CONTRACT: rendered 2 < required 3"):
            _enforce_shorts_contract(2, planned, "2026-06-01", False, stage="rendered")
        _enforce_shorts_contract(3, planned, "2026-06-01", False, stage="rendered")

    def test_message_names_day_and_escape_flag(self):
        with pytest.raises(RuntimeError, match=r"2026-06-01.*--allow-short-count"):
            _enforce_shorts_contract(9, 14, "2026-06-01", False, stage="rendered")

    def test_at_target_passes(self):
        _enforce_shorts_contract(14, 14, "2026-06-01", False)

    def test_no_target_passes(self):
        _enforce_shorts_contract(0, None, "2026-06-01", False)

    def test_allow_short_count_suppresses(self):
        _enforce_shorts_contract(2, 3, "2026-06-01", True, stage="rendered")

    def test_zero_planned_zero_rendered_passes(self):
        # A day with nothing above its timeline mean plans zero shorts: valid.
        _enforce_shorts_contract(0, 0, "2026-06-01", False, stage="rendered")

    def test_rendered_stage_in_message(self):
        with pytest.raises(RuntimeError, match="SHORTS-CONTRACT: rendered 8 < required 9"):
            _enforce_shorts_contract(8, 9, "2026-06-01", False, stage="rendered")
