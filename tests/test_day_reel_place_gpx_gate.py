"""A phone-clip day reel's county comes from the clip's GPS, else the day's GPX at the
clip's recording time (within 120 s), else the reel is refused; and one gate, before
any encode, refuses a reel missing its flag, title, place line or site text, or whose
text touches the subject or the platforms' interface."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from gomoveshift.publishing import day_reels
from tests.test_day_reel_rules import (
    DONEGAL,
    DUNGLOE_HIT,
    _Drive,
    _process,
    _request,
    flag_without_a_font,  # noqa: F401 (autouse)
    probe,  # noqa: F401, F811 (fixture)
)

UTC = timezone.utc
CLIP_TIME = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
AT = (55.1300, -8.3000)
LIVE = datetime(2026, 11, 25, 6, tzinfo=UTC)

GPX = """<?xml version="1.0"?>
<gpx version="1.1" creator="t" xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>
{points}
</trkseg></trk></gpx>"""


def _iso(offset_s):
    return datetime.fromtimestamp(CLIP_TIME.timestamp() + offset_s, UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _gpx_dir(tmp_path, *seconds_from_clip):
    folder = tmp_path / "gpx"
    folder.mkdir()
    points = "\n".join(
        f'<trkpt lat="55.13" lon="-8.3"><time>{_iso(s)}</time></trkpt>' for s in seconds_from_clip
    )
    (folder / "20261205.gpx").write_text(GPX.format(points=points), encoding="utf-8")
    return folder


def _place(gpx_dir, *, locate=lambda p: None, when=CLIP_TIME, place=""):
    return day_reels.checked_place(
        Path("clip.mp4"),
        place,
        locate=locate,
        county_of=lambda lat, lon: DONEGAL,
        places_fn=lambda q: [],
        gpx_dir=gpx_dir,
        clip_time=lambda p: when,
    )


def test_the_clips_own_gps_is_used_first_and_the_gpx_is_not_read(tmp_path):
    shown, note = _place(tmp_path / "absent", locate=lambda p: AT)
    assert shown == "County Donegal"
    assert "GPX" not in note


def test_a_clip_with_no_gps_takes_its_county_from_the_gpx_at_its_timestamp(tmp_path):
    shown, note = _place(_gpx_dir(tmp_path, 0, 60))
    assert shown == "County Donegal"
    assert "GPX 0s from 2026-12-05T10:00:00+00:00" in note


def test_the_gpx_point_nearest_the_clip_within_120_s_counts(tmp_path):
    shown, note = _place(_gpx_dir(tmp_path, 115))
    assert shown == "County Donegal" and "GPX 115s from" in note


def test_no_gps_and_a_gpx_point_over_120_s_away_refuses_the_reel(tmp_path):
    with pytest.raises(day_reels.PlaceNotFoundError, match="120 s"):
        _place(_gpx_dir(tmp_path, 130, -400))


def test_no_gps_and_no_gpx_folder_refuses_and_says_what_is_missing():
    with pytest.raises(day_reels.PlaceNotFoundError, match="no GPS.*GPX"):
        _place(None)


def test_no_gps_and_an_empty_gpx_folder_refuses(tmp_path):
    empty = tmp_path / "gpx"
    empty.mkdir()
    with pytest.raises(day_reels.PlaceNotFoundError, match="no GPX points"):
        _place(empty)


def test_no_gps_and_no_recording_time_refuses_never_guesses(tmp_path):
    with pytest.raises(day_reels.PlaceNotFoundError, match="recording time"):
        _place(_gpx_dir(tmp_path, 0), when=None)


def test_a_named_town_still_needs_a_fix_and_the_gpx_supplies_it(tmp_path):
    shown, note = day_reels.checked_place(
        Path("clip.mp4"),
        "Dungloe",
        locate=lambda p: None,
        county_of=lambda lat, lon: DONEGAL,
        places_fn=lambda q: [DUNGLOE_HIT],
        gpx_dir=_gpx_dir(tmp_path, 0),
        clip_time=lambda p: CLIP_TIME,
    )
    assert shown == "Dungloe" and "GPX 0s" in note


def test_the_pipeline_refuses_a_gpsless_reel_before_any_render(tmp_path, probe, monkeypatch):  # noqa: F811
    monkeypatch.setattr("gomoveshift.pipeline.gopro_gps.extract_location_coords", lambda p: None)
    outcomes, seen = _process(
        tmp_path, _Drive(r=_request()), live=lambda link: LIVE, place_check=None, gpx_dir=None
    )
    assert [o.state for o in outcomes] == ["refused"]
    assert "place" in outcomes[0].reason and "no GPS" in outcomes[0].reason
    assert seen == [], "nothing is rendered"


# --- the pre-render gate -------------------------------------------------------------


def test_the_gate_names_every_missing_item():
    text = "; ".join(day_reels.required_text_problems(title="", place="", flag=False))
    for item in ("title card", "place line", "flag"):
        assert item in text
    assert day_reels.required_text_problems(title="Day 20", place="County Donegal", flag=True) == []


def test_the_gate_refuses_a_filter_graph_without_the_site_text():
    kept = dict(title="Day 20", place="County Donegal", flag=True)
    problems = day_reels.required_text_problems(**kept, vf="drawtext=text='nothing'")
    assert any("site text" in p for p in problems)
    vf = f"drawtext=text='{day_reels.escape_ffmpeg_text(day_reels.SITE_TEXT)}'"
    assert not day_reels.required_text_problems(**kept, vf=vf)


def test_a_reel_with_no_flag_is_refused_before_any_render(tmp_path, probe):  # noqa: F811
    outcomes, seen = _process(
        tmp_path,
        _Drive(r=_request()),
        live=lambda link: LIVE,
        trip_country_lookup=lambda link, d: None,
    )
    assert [o.state for o in outcomes] == ["refused"]
    assert "flag" in outcomes[0].reason and "not rendered" in outcomes[0].reason
    assert seen == []


def test_a_reel_with_no_place_line_is_refused_before_any_render(tmp_path, probe):  # noqa: F811
    outcomes, seen = _process(
        tmp_path,
        _Drive(r=_request()),
        live=lambda link: LIVE,
        place_check=lambda source, place: ("", "none shown: no county"),
    )
    assert [o.state for o in outcomes] == ["refused"]
    assert "place line" in outcomes[0].reason
    assert seen == []


def test_the_real_renderer_burns_with_the_complete_gate_on(tmp_path, monkeypatch):
    """Every render path (GPU, and the CPU child) goes through ``_default_renderer``."""
    import gomoveshift.pipeline.photos.night_private_video as npv
    import gomoveshift.pipeline.reel_audio as reel_audio

    class Audio:
        audio_filter = None

        def evidence(self):
            return {}

    seen = {}
    monkeypatch.setattr(npv, "_render_private_video", lambda s, o, m: {})
    monkeypatch.setattr(reel_audio, "plan_reel_audio", lambda p: Audio())
    monkeypatch.setattr(day_reels, "burn_site_text", lambda *a, **k: seen.update(k) or a[1])
    day_reels._default_renderer(
        tmp_path / "s.mp4", tmp_path / "o.mp4", tmp_path / "m.mkv",
        title="Day 1", place="X", country="Ireland",
    )  # fmt: skip
    assert seen.get("require_complete") is True


def test_the_burn_gate_refuses_a_plan_missing_its_place_and_flag_before_encoding(
    tmp_path, monkeypatch
):
    site = day_reels.escape_ffmpeg_text(day_reels.SITE_TEXT)
    plan = day_reels.BurnPlan(
        (1080, 1920), "", [], None, {"bands": {"site": {}, "title": {}}}, 0.5,
        f"drawtext=text='{site}'", [],
    )  # fmt: skip
    monkeypatch.setattr(day_reels, "plan_burn", lambda *a, **k: plan)
    out = tmp_path / "o.mp4"
    with pytest.raises(RuntimeError, match="place line") as err:
        day_reels.burn_site_text(tmp_path / "s.mp4", out, "Day 1", require_complete=True)
    assert "flag" in str(err.value)
    assert not out.exists()
