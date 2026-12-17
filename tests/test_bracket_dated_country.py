"""``--bracket-dated-country``: a GPS-less drive whose bracket fixes agree only on the country.

2026-12-01: Kerry (fixes 41.6 h apart) and Early Clonakilty (43.8 h) are over the 36 h county
cap, so only the country is provable, and a bare "Ireland" names no place a viewer can check
(``common_region`` refuses it). The owner's decision: title such a drive with the country plus
the recording date, "Ireland (Sep 16, 2025)", a date title nobody can call wrong. It is opt-in
(``--bracket-dated-country``, only beside ``--bracket-gpx``); without it the refusal stands.
"""

from __future__ import annotations

import dataclasses
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from test_bracket_route import CORK, KERRY, _pair

from gomoveshift.cli.parser import _build_parser, _validate_per_lf_location_args
from gomoveshift.pipeline import bracket_route as br
from gomoveshift.pipeline import longform_metadata as lm
from gomoveshift.pipeline.validation.content_gates import bare_country_problem

LABEL = "Ireland (Sep 16, 2025)"
DAY = date(2025, 9, 16)
T0 = datetime(2025, 9, 16, 9, 0, tzinfo=timezone.utc)
# Kerry: 41.6 h apart, so over the county/state cap and inside the country cap.
KERRY_GAP = T0 + timedelta(hours=41.6)


def _parser():
    with patch("importlib.metadata.version", return_value="0"):
        return _build_parser()


def _parse(*extra):
    return _parser().parse_args(["drive", "/src", *extra])


# -- the common region ------------------------------------------------------------------


def test_country_only_agreement_with_the_flag_is_the_dated_label():
    assert br.common_region(KERRY, CORK, dated_country=DAY) == ("country_dated", LABEL)


def test_the_date_has_no_zero_padding_and_an_english_abbreviated_month():
    label = br.common_region(KERRY, CORK, dated_country=date(2025, 3, 5))[1]
    assert label == "Ireland (Mar 5, 2025)"
    assert br.common_region(KERRY, CORK, dated_country=date(2025, 12, 31))[1] == (
        "Ireland (Dec 31, 2025)"
    )


def test_without_the_flag_two_counties_earn_the_leg_not_the_country():
    assert br.common_region(KERRY, CORK) == ("counties", "County Kerry to County Cork")
    with pytest.raises(br.BracketRouteRefusedError, match="no common region"):
        br.common_region(KERRY, CORK, ("county", "state"))


def test_the_flag_never_widens_a_level_whose_cap_the_gap_exceeds():
    # country level not allowed (gap over 48 h): still refused, flag or not
    with pytest.raises(br.BracketRouteRefusedError):
        br.common_region(KERRY, CORK, ("county", "state"), dated_country=DAY)


def test_the_flag_never_replaces_a_measured_county():
    assert br.common_region(KERRY, KERRY, dated_country=DAY) == ("county", "County Kerry, Ireland")


def test_the_flag_does_not_make_different_countries_agree():
    usa = {"county": "Adams County", "state": "Pennsylvania", "country": "United States"}
    with pytest.raises(br.BracketRouteRefusedError, match="no common region"):
        br.common_region(KERRY, usa, dated_country=DAY)


# -- resolving from two files -----------------------------------------------------------


def _resolve(tmp_path, *, dates=("2025-09-16",), dated=True, gap_h=41.6):
    before, after = _pair(tmp_path, before_end=T0, after_start=T0 + timedelta(hours=gap_h))
    return br.resolve_bracket_route(
        before,
        after,
        geocode_fn=lambda lat, lon: KERRY if lat < 52.05 else CORK,
        footage_dates=list(dates),
        workdir=tmp_path / "w",
        dated_country=dated,
    )


def test_resolve_names_the_country_and_the_one_recording_date(tmp_path):
    route = _resolve(tmp_path)
    assert (route.level, route.label) == ("country_dated", LABEL)
    assert route.gap_h == pytest.approx(41.6, abs=0.1)


def test_resolve_without_the_flag_names_the_county_leg_of_the_same_fixes(tmp_path):
    route = _resolve(tmp_path, dated=False)
    assert (route.level, route.label) == ("counties", "County Kerry to County Cork")


def test_a_dated_label_needs_exactly_one_recording_date(tmp_path):
    with pytest.raises(br.BracketRouteRefusedError, match="recording date"):
        _resolve(tmp_path, dates=())
    with pytest.raises(br.BracketRouteRefusedError, match="recording date"):
        _resolve(tmp_path, dates=("2025-09-16", "2025-09-17"))


def test_the_record_keeps_the_date_and_round_trips(tmp_path):
    route = _resolve(tmp_path)
    record = route.to_record()
    assert record["level"] == "country_dated" and record["dated_on"] == "2025-09-16"
    assert br.BracketRoute.from_record(record) == route
    assert br.bracket_record_valid(record)


def test_an_undated_record_keeps_its_old_shape(tmp_path):
    before, after = _pair(tmp_path)
    route = br.resolve_bracket_route(
        before,
        after,
        geocode_fn=lambda lat, lon: KERRY,
        footage_dates=["2025-09-16"],
        workdir=tmp_path / "w",
    )
    assert "dated_on" not in route.to_record()


def test_a_dated_record_past_the_country_cap_is_invalid(tmp_path):
    record = _resolve(tmp_path).to_record()
    assert not br.bracket_record_valid({**record, "gap_h": 49.0})


def test_a_resumed_dated_record_recomputes_to_its_own_label(tmp_path):
    record = _resolve(tmp_path).to_record()
    assert br.recomputed_region(record) == ("country_dated", LABEL)


def test_a_dated_record_with_no_date_earns_nothing_on_resume(tmp_path):
    record = _resolve(tmp_path).to_record()
    record.pop("dated_on")
    assert br.recomputed_region(record) is None


def test_the_ladder_awards_the_dated_level_the_country_tier():
    assert br.BRACKET_LEVEL_TIER["country_dated"] == 4


def test_system_review_names_the_dated_label_and_level(tmp_path):
    outcome = br.bracket_outcome(_resolve(tmp_path).to_record())
    assert outcome["refused"] is False and outcome["label_requested"] == LABEL
    assert "country_dated level" in outcome["reason"]


# -- the gates --------------------------------------------------------------------------


def test_the_bare_country_gate_passes_the_dated_label_and_still_refuses_the_bare_one():
    assert bare_country_problem(LABEL) is None
    assert bare_country_problem(f"{LABEL} in 4K") is None
    assert bare_country_problem("Ireland")
    assert bare_country_problem("Ireland in 4K")


# -- argparse ---------------------------------------------------------------------------


def test_the_flag_is_refused_without_bracket_gpx():
    import argparse

    with pytest.raises(argparse.ArgumentTypeError, match="--bracket-gpx"):
        _validate_per_lf_location_args(_parse("--bracket-dated-country"))


def test_the_flag_beside_bracket_gpx_passes_validation(tmp_path):
    before, after = _pair(tmp_path)
    args = _parse("--bracket-gpx", str(before), str(after), "--bracket-dated-country")
    assert args.bracket_dated_country is True
    _validate_per_lf_location_args(args)


def test_the_flag_defaults_to_the_sentinel():
    assert _parse().bracket_dated_country is None


# -- enrichment: one dated label on every LF --------------------------------------------


def _enrich(tmp_path, monkeypatch, **state_kw):
    from _state_helpers import make_state

    from gomoveshift.pipeline import gps_enrichment as ge

    before, after = _pair(tmp_path, before_end=T0, after_start=KERRY_GAP)
    lfs = [SimpleNamespace(index=1, segments=[]), SimpleNamespace(index=2, segments=[])]
    monkeypatch.setattr(ge, "_partition_lf_plans_by_date", lambda *a, **k: {"2025-09-16": lfs})
    queue = [KERRY, CORK]
    geocoder = SimpleNamespace(reverse_geocode_detailed=lambda lat, lon: queue.pop(0))
    monkeypatch.setattr(ge, "_build_shared_geocoder", lambda **k: geocoder)
    state = make_state(
        bracket_gpx=[str(before), str(after)],
        episode_dates=["2025-09-16"],
        output_base=str(tmp_path / "out"),
        **state_kw,
    )
    out = ge._enrich_per_lf_gps(
        state=state,
        real_plan=SimpleNamespace(regular_lfs=lfs),
        day_batches=[],
        episode_files=[],
        per_day_locations={},
        drive_wide_location="",
    )
    return state, out


def test_enrichment_with_the_flag_burns_the_dated_label_on_every_lf(tmp_path, monkeypatch):
    state, out = _enrich(tmp_path, monkeypatch, bracket_dated_country=True)
    assert out.per_lf_overrides == {1: LABEL, 2: LABEL}
    assert out.per_lf_ost_text_by_date["2025-09-16"] == {1: LABEL, 2: LABEL}
    assert state.bracket_route["label"] == LABEL
    assert state.bracket_route["level"] == "country_dated"
    assert state.location == LABEL


def test_enrichment_without_the_flag_burns_the_county_leg(tmp_path, monkeypatch):
    state, out = _enrich(tmp_path, monkeypatch)
    leg = "County Kerry to County Cork"
    assert out.per_lf_overrides == {1: leg, 2: leg}
    assert state.bracket_route["level"] == "counties"


# -- the title path, end to end ---------------------------------------------------------


def test_the_long_form_title_is_the_dated_label_in_4k():
    assert lm.assemble_final_title(LABEL) == "Ireland (Sep 16, 2025) in 4K"


RECORD = {"label": LABEL, "level": "country_dated", "gap_h": 41.6, "dated_on": "2025-09-16"}


def _short_posts(n=3):
    from gomoveshift.pipeline.social_generator import SocialGenerator, TitleFacts

    gen = SocialGenerator(location=LABEL, project_name="kerry", series_part=1, bracket_route=RECORD)
    facts = [
        TitleFacts(date="2025-09-16", ordinal=k, secs=38, place_ok=True) for k in range(1, n + 1)
    ]
    return gen.generate_all(
        num_shorts=n,
        per_short_locations=[LABEL] * n,
        per_short_regions=[[LABEL]] * n,
        per_short_title_facts=facts,
    )


@pytest.fixture
def _no_published(monkeypatch):
    monkeypatch.setattr(lm, "load_published_titles", lambda: set())


def test_shorts_keep_the_whole_dated_label_not_a_bare_country(_no_published):
    posts = _short_posts()
    assert posts
    # the drive leads, then the whole dated label (never a place alone; owner, 2026-12-06)
    assert posts[0].youtube_title == f"Driving through {LABEL}"
    for post in posts:
        assert LABEL in post.youtube_title
        assert post.sampled_regions == [LABEL]
        assert post.bracket_route == RECORD


def test_the_dated_label_gets_no_location_hashtag():
    from gomoveshift.pipeline.social_generator import _location_hashtags

    # the label's own comma must not split it into "#IrelandSep16" and "#2025"
    assert _location_hashtags(LABEL, RECORD) == []
    assert _location_hashtags("County Kerry, Ireland", RECORD) == ["#CountyKerry", "#Ireland"]


# -- flag plumbing ----------------------------------------------------------------------


def test_the_flag_is_a_registered_cli_wins_bool_sentinel():
    from gomoveshift.pipeline.drive_state_model import PipelineState
    from gomoveshift.pipeline.flag_registry import FLAG_REGISTRY, Semantic

    rule = next(r for r in FLAG_REGISTRY if r.cli_dest == "bracket_dated_country")
    assert rule.state_field == "bracket_dated_country"
    assert rule.semantic is Semantic.SENTINEL_CLI_WINS and rule.coerce is bool
    assert "bracket_dated_country" in {f.name for f in dataclasses.fields(PipelineState)}


def test_the_drive_handler_hands_the_flag_to_the_orchestrator():
    import inspect

    from gomoveshift.pipeline.drive_orchestrator import DrivePipelineOrchestrator

    assert "bracket_dated_country" in inspect.signature(DrivePipelineOrchestrator.run).parameters
    src = Path("gomoveshift/cli/handlers/drive.py").read_text()
    assert 'bracket_dated_country=getattr(args, "bracket_dated_country", None)' in src


# -- from-recipe and the backlog --------------------------------------------------------


def test_from_recipe_allows_the_flag_as_an_override():
    from gomoveshift.cli import from_recipe

    assert from_recipe.OVERRIDE_FLAGS["--bracket-dated-country"] == 0
    target, overrides = from_recipe._split_overrides(
        ["--from-recipe", "ireland-2025-09-16-kerry-to-cork", "--bracket-dated-country"]
    )
    assert target == "ireland-2025-09-16-kerry-to-cork"
    assert overrides == ["--bracket-dated-country"]


def _row_with(row, **extra):
    """The pinned Waypost ``BacklogRow`` plus fields its loader does not know yet."""
    cls = dataclasses.make_dataclass(
        "DatedRow",
        [(k, type(v), dataclasses.field(default=v)) for k, v in extra.items()],
        bases=(type(row),),
        frozen=True,
    )
    base = {f.name: getattr(row, f.name) for f in dataclasses.fields(row)}
    base.update(extra)
    return cls(**base)


def test_a_dated_row_launches_with_the_flag(tmp_path):
    from test_health_backlog_launch import Rig

    rig = Rig(tmp_path)
    before, after = _pair(tmp_path)
    rig.rows[0] = _row_with(
        rig.rows[0], bracket_gpx=(str(before), str(after)), bracket_dated_country=True
    )
    res = rig.run()
    assert res["project"] == rig.rows[0].project, res
    flat = " ".join(map(str, rig.launches[0][0]))
    assert f"--bracket-gpx {before} {after} --bracket-dated-country" in flat


def test_a_row_without_the_flag_launches_without_it(tmp_path):
    from test_health_backlog_launch import Rig

    rig = Rig(tmp_path)
    before, after = _pair(tmp_path)
    rig.rows[0] = _row_with(rig.rows[0], bracket_gpx=(str(before), str(after)))
    rig.run()
    assert "--bracket-dated-country" not in " ".join(map(str, rig.launches[0][0]))


def test_a_dated_row_with_no_bracket_pair_is_skipped(tmp_path):
    from test_health_backlog_launch import Rig

    rig = Rig(tmp_path)
    rig.rows[0] = _row_with(rig.rows[0], bracket_dated_country=True)
    res = rig.run()
    assert res["project"] == "day-b"
    assert "bracket_dated_country" in res["skipped"][0]["reason"]
