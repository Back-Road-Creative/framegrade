"""``--short-county DATE:RANK`` burns the clip's own voted county on that short.

A clip that drives through a hamlet named like a nearby beach or landmark burns
that name (the settlement is on the trace, so the label is GPS-true), but a
viewer reads it as the landmark. The operator can ask for that one short to
carry the county instead. Robust by construction: the flag names a short, never
text, so the burned county is still the clip's own GPS vote and nothing the
operator types can reach the pixels.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import gomoveshift.pipeline.day_pipeline as dp
from gomoveshift.cli.parser import _short_county_arg
from gomoveshift.pipeline.gps_enrichment import _make_short_ost_text_fn
from gomoveshift.pipeline.title_builder import DominantLocation

_TRIMMED = [
    (2995.0, 51.567501, -9.002158),
    (3010.0, 51.5689, -9.0022),
    (3031.0, 51.570346, -9.002470),
]
_SHORT = SimpleNamespace(rank=6, start_sec=2995.0, end_sec=3031.9)
_HAMLET = ("Owenahincha", 51.5677669, -9.0019652)  # 0.03 km from the trace


def _fn(dom, destination=None):
    fn = _make_short_ost_text_fn(object(), poi_source=lambda _b: [], places_fn=lambda _q: [_HAMLET])
    patches = [
        patch("gomoveshift.pipeline.gps_enrichment.dominant_location", return_value=dom),
        patch(
            "gomoveshift.pipeline.gps_enrichment._resolve_short_destination",
            return_value=destination,
        ),
    ]
    return fn, patches


def _call(dom, destination=None, **kw):
    fn, patches = _fn(dom, destination)
    with patches[0], patches[1]:
        return fn(_TRIMMED, _SHORT, **kw)


_CORK = DominantLocation(county="County Cork", state=None, name="Owenahincha")


class TestArg:
    def test_date_rank_is_kept(self):
        assert _short_county_arg(" 2025-09-20:6 ") == "2025-09-20:6"

    @pytest.mark.parametrize(
        "raw", ["6", "2025-09-20", "2025-9-20:6", "2025-09-20:0", "2025-09-20:x", "2025-13-01:1"]
    )
    def test_bad_shapes_refused(self, raw):
        with pytest.raises(argparse.ArgumentTypeError):
            _short_county_arg(raw)

    def test_drive_parser_accumulates(self):
        with patch("importlib.metadata.version", return_value="0"):
            from gomoveshift.cli.parser import _build_parser

            parser = _build_parser()
        args = parser.parse_args(
            ["drive", "/x", "--short-county", "2025-09-20:6", "--short-county", "2025-09-20:9"]
        )
        assert args.short_county == ["2025-09-20:6", "2025-09-20:9"]
        assert parser.parse_args(["drive", "/x"]).short_county is None


class TestClosure:
    def test_settlement_on_trace_burns_by_default(self):
        assert _call(_CORK) == "Owenahincha"

    def test_county_only_burns_the_voted_county(self):
        assert _call(_CORK, county_only=True) == "County Cork"

    def test_county_only_beats_a_destination(self):
        assert _call(_CORK, destination="Galley Head Lighthouse", county_only=True) == "County Cork"

    def test_county_only_keeps_the_state_suffix(self):
        dom = DominantLocation(county="Montgomery County", state="Virginia", name="Den Hill")
        assert _call(dom, county_only=True) == "Montgomery County, Virginia"

    def test_county_only_without_a_county_degrades(self):
        """No voted county: return None so the caller's hard gate refuses the short."""
        dom = DominantLocation(county=None, state="Virginia", name="Den Hill")
        assert _call(dom, county_only=True) is None


_PTS = [(float(i), 51.56 + i * 0.0002, -9.0) for i in range(80)]


def _render(monkeypatch, tmp_path, state, n=2):
    monkeypatch.setattr(dp, "_render_short_ffmpeg", lambda **kw: True)
    monkeypatch.setattr(dp, "trim_gps_to_clip_timeline", lambda p, r: p)
    monkeypatch.setattr(
        dp, "_resolve_short_ost_text", lambda c, p, r, d, drive_location=None: (c, 0)
    )
    monkeypatch.setattr(dp, "compute_day_file_boundaries", lambda b: [])
    monkeypatch.setattr(dp, "assign_shorts_to_lfs_by_source_window", lambda **k: {1: range(n)})
    calls = []

    def label_fn(pts, short_range, *, county_only=False):
        calls.append((short_range.rank, county_only))
        return "County Cork" if county_only else "Owenahincha"

    _, _, entries = dp._render_day_shorts(
        day_dir=tmp_path,
        date="2025-09-20",
        day_batch=SimpleNamespace(episodes=[]),
        short_ranges=[
            SimpleNamespace(rank=i + 1, start_sec=i * 40.0, end_sec=i * 40.0 + 38.0)
            for i in range(n)
        ],
        allow_short_count=True,
        gps_points_by_date={"2025-09-20": _PTS},
        lf_plans=[SimpleNamespace(index=1)],
        per_lf_ost_text={1: "County Cork, Ireland"},
        per_lf_locations={1: "County Cork"},
        location="Drive Wide",
        short_ost_text_fn=label_fn,
        master_source_for_extract=Path("/dev/null"),
        state=state,
    )
    return {e["rank"]: e for e in entries}, calls


_CONFIRMED = {"ost_audit_confirmed": True, "ost_audit_confirmed_this_run": True}


class TestRender:
    def test_requested_rank_burns_county_others_untouched(self, monkeypatch, tmp_path):
        state = dict(_CONFIRMED, short_county=["2025-09-20:2"])
        entries, calls = _render(monkeypatch, tmp_path, state)
        assert entries[2]["ost_text"] == "County Cork"
        assert entries[2]["place_source"] == "clip_gps"
        assert entries[1]["ost_text"] == "Owenahincha"
        assert (1, False) in calls and (2, True) in calls

    def test_other_dates_do_not_match(self, monkeypatch, tmp_path):
        state = dict(_CONFIRMED, short_county=["2025-09-21:2"])
        entries, _ = _render(monkeypatch, tmp_path, state)
        assert entries[2]["ost_text"] == "Owenahincha"

    def test_object_state_is_read_too(self):
        state = SimpleNamespace(short_county=["2025-09-20:1"])
        assert dp._short_county_requested(state, "2025-09-20", 1)
        assert not dp._short_county_requested(state, "2025-09-20", 2)
        assert not dp._short_county_requested(None, "2025-09-20", 1)
        assert not dp._short_county_requested({}, "2025-09-20", 1)

    def test_label_fn_without_the_keyword_still_works_when_unrequested(self, monkeypatch, tmp_path):
        """Two-argument label functions (single-video path, test fakes) are only
        ever called the old way when no short asks for its county."""
        monkeypatch.setattr(dp, "_render_short_ffmpeg", lambda **kw: True)
        monkeypatch.setattr(dp, "trim_gps_to_clip_timeline", lambda p, r: p)
        monkeypatch.setattr(
            dp, "_resolve_short_ost_text", lambda c, p, r, d, drive_location=None: (c, 0)
        )
        monkeypatch.setattr(dp, "compute_day_file_boundaries", lambda b: [])
        monkeypatch.setattr(dp, "assign_shorts_to_lfs_by_source_window", lambda **k: {1: range(1)})
        _, _, entries = dp._render_day_shorts(
            day_dir=tmp_path,
            date="2025-09-20",
            day_batch=SimpleNamespace(episodes=[]),
            short_ranges=[SimpleNamespace(rank=1, start_sec=0.0, end_sec=38.0)],
            allow_short_count=True,
            gps_points_by_date={"2025-09-20": _PTS},
            lf_plans=[SimpleNamespace(index=1)],
            per_lf_ost_text={1: "County Cork, Ireland"},
            per_lf_locations={1: "County Cork"},
            location="Drive Wide",
            short_ost_text_fn=lambda p, s: "Owenahincha",
            master_source_for_extract=Path("/dev/null"),
            state=dict(_CONFIRMED),
        )
        assert entries[0]["ost_text"] == "Owenahincha"
