"""Bracket fixes in two counties of one country name the county leg.

2026-12-05, ireland-2025-09-16-kerry-to-cork: no clip has GPS; the fix before is in
County Kerry and the fix after in County Cork, 41.6 h apart. The county cap (36 h)
is exceeded, so the label fell to the bare country "Ireland", which is refused. The
fixes did measure both ends of the leg, so the drive earns "County Kerry to County
Cork" (level ``counties``): the counterpart of the two-state leg. It claims the leg
between two measured fixes, never that the footage is in one county.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from gomoveshift.pipeline import bracket_route as br
from gomoveshift.pipeline import ost_system_review as osr
from gomoveshift.pipeline.location_evidence import (
    TitleEvidenceError,
    bracket_backs_title,
    refuse_unsupported_title,
)
from gomoveshift.pipeline.social_generator import (
    SocialGenerator,
    TitleFacts,
    _location_hashtags,
    backed_bracket_label,
)
from gomoveshift.pipeline.validation.content_gates import (
    award_tier_for_evidence,
    bare_country_problem,
)

LABEL = "County Kerry to County Cork"
KERRY = {"county": "County Kerry", "state": None, "country": "Ireland"}
CORK = {"county": "County Cork", "state": None, "country": "Ireland"}
UNRESOLVED = {"county": None, "state": None, "country": "Ireland"}
ROANOKE_VA = {"county": "Roanoke County", "state": "Virginia", "country": "United States"}
FRANKLIN_PA = {"county": "Franklin County", "state": "Pennsylvania", "country": "United States"}
T_BEFORE = datetime(2025, 9, 15, 16, 26, 20, tzinfo=timezone.utc)
T_AFTER = datetime(2025, 9, 17, 10, 0, 2, tzinfo=timezone.utc)


def _record(gap_h=41.6, label=LABEL, level="counties"):
    return {
        "label": label,
        "level": level,
        "gap_h": gap_h,
        "before": {"time": "2025-09-15T16:26:20Z"},
        "after": {"time": "2025-09-17T10:00:02Z"},
        "before_place": KERRY,
        "after_place": CORK,
    }


def _gpx(path, lat, lon, when):
    stamp = when.strftime("%Y-%m-%dT%H:%M:%SZ")
    path.write_text(
        '<?xml version="1.0"?><gpx version="1.1" creator="t"><trk><trkseg>'
        f'<trkpt lat="{lat}" lon="{lon}"><time>{stamp}</time></trkpt>'
        "</trkseg></trk></gpx>"
    )
    return path


def test_kerry_to_cork_at_41_6_h_earns_the_county_leg(tmp_path):
    before = _gpx(tmp_path / "b.gpx", 51.846192, -9.571741, T_BEFORE)
    after = _gpx(tmp_path / "a.gpx", 51.623363, -8.891719, T_AFTER)
    places = iter([KERRY, CORK])
    route = br.resolve_bracket_route(
        before,
        after,
        geocode_fn=lambda lat, lon: next(places),
        footage_dates=["2025-09-16"],
    )
    assert (route.level, route.label) == ("counties", LABEL)
    assert round(route.gap_h, 1) == 41.6
    record = route.to_record()
    assert br.bracket_record_valid(record) is True
    assert br.recomputed_region(record) == ("counties", LABEL)


def test_county_leg_runs_in_travel_order():
    assert br.common_region(KERRY, CORK) == ("counties", LABEL)
    assert br.common_region(CORK, KERRY) == ("counties", "County Cork to County Kerry")


def test_same_county_on_both_ends_keeps_the_single_county_label():
    assert br.common_region(KERRY, KERRY) == ("county", "County Kerry, Ireland")
    # past the county cap it still never becomes a leg or a bare country
    with pytest.raises(br.BracketRouteRefusedError, match="only on the country"):
        br.common_region(KERRY, KERRY, ("country",))


@pytest.mark.parametrize(
    "before,after",
    [(UNRESOLVED, CORK), (KERRY, UNRESOLVED), (UNRESOLVED, UNRESOLVED)],
)
def test_an_unresolved_county_earns_no_label(before, after):
    with pytest.raises(br.BracketRouteRefusedError, match="only on the country"):
        br.common_region(before, after)


def test_counties_in_different_countries_are_refused():
    other = {"county": "County Down", "state": None, "country": "United Kingdom"}
    with pytest.raises(br.BracketRouteRefusedError):
        br.common_region(KERRY, other)


def test_a_county_with_a_state_and_one_without_is_refused():
    # one end names a state the other lacks: no like-for-like leg
    with_state = {"county": "County Cork", "state": "Munster", "country": "Ireland"}
    with pytest.raises(br.BracketRouteRefusedError):
        br.common_region(KERRY, with_state)


def test_the_leg_is_claimed_under_the_country_cap_and_never_attested():
    assert br.BRACKET_MAX_GAP_H_BY_LEVEL["counties"] == br.BRACKET_MAX_GAP_H_BY_LEVEL["country"]
    assert br.BRACKET_LEVEL_TIER["counties"] == 4
    assert "counties" not in br.ATTESTABLE_LEVELS
    # past every cap there is no leg at all
    with pytest.raises(br.BracketRouteRefusedError):
        br.common_region(KERRY, CORK, ())
    assert br.bracket_record_valid(_record(gap_h=48.5)) is False
    assert br.bracket_record_valid(_record(gap_h=41.6)) is True


def test_the_states_leg_is_unchanged():
    assert br.common_region(ROANOKE_VA, FRANKLIN_PA) == ("states", "Virginia to Pennsylvania")
    assert br.BRACKET_MAX_GAP_H_BY_LEVEL["states"] == br.BRACKET_MAX_GAP_H_BY_LEVEL["state"]
    with pytest.raises(br.BracketRouteRefusedError, match="only on the country"):
        br.common_region(ROANOKE_VA, FRANKLIN_PA, ("country",))


def test_the_title_passes_the_bare_country_gate_and_the_recompute():
    assert bare_country_problem(LABEL) is None
    assert bare_country_problem(f"{LABEL} in 4K") is None
    assert br.recomputed_region(_record()) == ("counties", LABEL)
    # a label the record no longer earns is not re-confirmed
    assert br.recomputed_region(_record(gap_h=50.0)) is None


def test_the_tier_is_the_bracket_only_tier():
    assert award_tier_for_evidence({"gps_points": None, "bracket": _record()}) == (None, 4)


def test_the_review_reason_names_both_ends_of_the_leg():
    reason = br.bracket_outcome(_record())["reason"]
    assert "County Kerry" in reason and "County Cork" in reason
    assert "both geocode" not in reason


def test_a_short_burning_the_leg_label_earns_the_bracket_source():
    evidence = {"bracket_route": _record(), "placeless_label": None}
    assert osr.unmeasured_place_source(evidence, LABEL) == osr.BRACKET_SOURCE
    assert osr.unmeasured_place_source(evidence, "Ireland") is None


@pytest.mark.parametrize("title", [LABEL, f"{LABEL} in 4K — Part 1 of 2", f"{LABEL} | 4K Drive"])
def test_the_leg_title_is_backed_by_the_bracket_record(title):
    assert bracket_backs_title(title, _record())
    refuse_unsupported_title(title, None, lf_index=1, bracket=_record())


@pytest.mark.parametrize(
    "title",
    [
        "County Cork to County Kerry in 4K",  # against the measured travel order
        "County Kerry to County Corkery in 4K",  # a longer name, not the leg
        "Killarney to Cork in 4K",  # towns the bracket never measured
    ],
)
def test_the_county_leg_backs_nothing_but_its_own_label(title):
    with pytest.raises(TitleEvidenceError):
        refuse_unsupported_title(title, None, lf_index=1, bracket=_record())


def test_a_county_leg_record_past_its_cap_backs_no_title():
    assert not bracket_backs_title(LABEL, _record(gap_h=50.0))


def test_a_leg_record_does_not_back_the_other_legs_label():
    # a county-leg record's label is checked against its own recomputed region
    assert not bracket_backs_title("Virginia to Pennsylvania", _record())


def test_shorts_keep_the_whole_leg_and_never_place_the_clip_in_one_county():
    assert backed_bracket_label(LABEL, _record()) == LABEL
    assert _location_hashtags(LABEL, _record()) == []
    gen = SocialGenerator(
        location=LABEL, project_name="kerry-to-cork", series_part=1, bracket_route=_record()
    )
    facts = [TitleFacts(date="2025-09-16", ordinal=k, secs=38, place_ok=True) for k in (1, 2)]
    posts = gen.generate_all(
        num_shorts=2,
        per_short_locations=[LABEL] * 2,
        per_short_regions=[[LABEL]] * 2,
        per_short_title_facts=facts,
    )
    assert posts
    for post in posts:
        assert LABEL in post.youtube_title
        assert post.sampled_regions == [LABEL]
        assert post.bracket_route == _record()
        stripped = post.youtube_title.replace(LABEL, "")
        assert "Kerry" not in stripped and "Cork" not in stripped
        assert " in County" not in post.youtube_title
