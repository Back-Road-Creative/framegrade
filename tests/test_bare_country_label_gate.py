"""A place label may never be only a country.

2026-12-01: a County Kerry drive rendered with its title and on-screen place as
just "Ireland". A bracket-route day (no GPS of its own) took the country both
bracket fixes agreed on, and no gate rejected it. Now the bracket refuses a
country-only agreement, and every location gate refuses a bare country, GPS or
not, so a render stops before encode or upload instead of shipping it.
"""

import pytest

from gomoveshift.pipeline.drive_phases.phase_bc_day_first import (
    _assert_pre_encode_location_invariant,
)
from gomoveshift.pipeline.validation.content_gates import (
    bare_country_problem,
    check_location_invariant,
    check_short_location_invariant,
)


@pytest.mark.parametrize(
    "label",
    ["Ireland", "ireland", "Ireland in 4K", "Éire", "United States", "USA", "Northern Ireland"],
)
def test_bare_countries_are_problems(label):
    assert bare_country_problem(label)


@pytest.mark.parametrize(
    "label",
    [
        "County Kerry, Ireland",
        "Kenmare to Sneem",
        "Owenahincha",
        "Montgomery County, Virginia",
        "Ireland's Eye",
        "",
        None,
    ],
)
def test_real_places_are_not(label):
    assert bare_country_problem(label) is None


def test_the_resolved_model_country_counts():
    assert bare_country_problem("Iceland", country="Iceland")
    assert bare_country_problem("Iceland") is None


def test_lf_gate_refuses_a_bare_country_with_no_resolved_model():
    """The GPS-less case: the gate used to skip, and "Ireland" shipped."""
    gate = check_location_invariant({"title": "Ireland in 4K", "location": "Ireland"})
    assert not gate.passed
    assert "only a country" in gate.message


def test_lf_gate_refuses_a_bare_country_with_a_resolved_model():
    gate = check_location_invariant(
        {
            "title": "Ireland",
            "location": "Ireland",
            "resolved_location": {"regions": ["County Kerry, Ireland"], "country": "Ireland"},
        }
    )
    assert not gate.passed


def test_lf_gate_still_skips_a_real_label_with_no_model():
    gate = check_location_invariant({"title": "County Kerry", "location": "County Kerry"})
    assert gate.passed


def test_short_gate_refuses_a_bare_country_even_with_no_regions():
    gate = check_short_location_invariant("Ireland", [])
    assert not gate.passed


def test_pre_encode_gate_refuses_a_gps_less_bare_country():
    with pytest.raises(RuntimeError, match="only a country"):
        _assert_pre_encode_location_invariant({1: "Ireland"}, {}, evidence_by_lf={})


def test_pre_encode_gate_lets_a_gps_less_county_through():
    _assert_pre_encode_location_invariant({1: "County Kerry"}, {}, evidence_by_lf={})
