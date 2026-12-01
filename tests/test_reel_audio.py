"""The reel sound check: fixed thresholds over ffmpeg measurements (reel_audio)."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path

import pytest

from gomoveshift.pipeline import reel_audio as ra

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")

EBUR128_TAIL = """
[Parsed_ebur128_0 @ 0x1] Summary:

  Integrated loudness:
    I:         -20.5 LUFS
    Threshold: -33.1 LUFS

  Loudness range:
    LRA:        21.3 LU
    Threshold: -44.1 LUFS
    LRA low:   -38.1 LUFS
    LRA high:  -16.8 LUFS

  True peak:
    Peak:       -5.9 dBFS
[silencedetect @ 0x2] silence_start: 30.8446
[Parsed_volumedetect_0 @ 0x4] n_samples: 0
[Parsed_volumedetect_2 @ 0x3] n_samples: 3360000
[Parsed_volumedetect_2 @ 0x3] mean_volume: -24.9 dB
[Parsed_volumedetect_2 @ 0x3] max_volume: -5.9 dB
[Parsed_volumedetect_2 @ 0x3] histogram_5db: 12
[Parsed_volumedetect_2 @ 0x3] histogram_6db: 80
"""


def _report(**over) -> ra.AudioReport:
    base = dict(
        has_audio=True,
        duration_s=10.0,
        integrated_lufs=-16.0,
        lra=6.0,
        true_peak_db=-3.0,
        peak_db=-3.0,
        clipped_share=0.0,
        window_db=(-18.0, -19.0, -20.0, -18.5, -19.5),
        window_low_db=(-30.0, -31.0, -32.0, -30.0, -31.0),
        dead_spans=(),
    )
    base.update(over)
    return ra.AudioReport(**base)


# --- parsing --------------------------------------------------------------


def test_ebur128_summary_and_overall_peaks_are_read_from_the_summary_block():
    assert ra.parse_ebur128_summary(EBUR128_TAIL) == {
        "integrated_lufs": -20.5,
        "lra": 21.3,
        "true_peak_db": -5.9,
    }
    # The empty block ffmpeg prints first is not the measurement.
    assert ra.parse_volumedetect(EBUR128_TAIL) == {"peak_db": -5.9, "clipped_share": 0.0}
    clipped = "n_samples: 1000\nmax_volume: 0.0 dB\nhistogram_0db: 20\n"
    assert ra.parse_volumedetect(clipped) == {"peak_db": 0.0, "clipped_share": 0.02}


def test_an_open_silence_runs_to_the_end_of_the_file():
    assert ra.parse_silences(EBUR128_TAIL, 35.0095) == ((30.84, 35.01),)
    closed = "silence_start: 1.0\nsilence_end: 2.5 | silence_duration: 1.5\n"
    assert ra.parse_silences(closed, 10.0) == ((1.0, 2.5),)


def test_window_rms_reads_digital_silence_as_minus_infinity():
    text = (
        "lavfi.astats.Overall.RMS_level=-16.08\n"
        "lavfi.astats.Overall.RMS_level=-inf\n"
        "lavfi.astats.Overall.RMS_level=-864.97\n"
    )
    assert ra.parse_window_rms(text) == (-16.08, -math.inf, -math.inf)


# --- judging --------------------------------------------------------------


def test_clean_even_sound_has_no_problems_and_scores_100():
    assert ra.problems(_report()) == ()
    assert ra.sound_score(_report()) == 100
    assert ra.describe(()) == "sounds clean"


@pytest.mark.parametrize(
    "over, problem",
    [
        ({"has_audio": False}, "no_audio"),
        ({"integrated_lufs": -48.0}, "near_silent"),
        ({"integrated_lufs": None}, "near_silent"),
        ({"peak_db": 0.0, "clipped_share": 0.02}, "clipping"),
        # Rumble: the band under 150 Hz is within 3 dB of the whole sound.
        ({"window_low_db": (-19.0, -31.0, -32.0, -30.0, -31.0)}, "wind_rumble"),
        # One clip 30 dB under the loudest.
        ({"window_db": (-16.0, -18.0, -46.0, -18.0, -17.0)}, "uneven_levels"),
        ({"dead_spans": ((8.0, 10.0),)}, "sound_cuts_out"),
    ],
)
def test_each_problem_is_found_from_its_threshold(over, problem):
    assert problem in ra.problems(_report(**over))
    assert ra.sound_score(_report(**over)) < 100


@pytest.mark.parametrize(
    "over",
    [
        {"peak_db": 0.0, "clipped_share": 0.0002},  # a few samples at full scale
        # Rumble is judged only where the sound can be heard.
        {
            "window_db": (-25.0, -46.0, -26.0, -25.0, -26.0),
            "window_low_db": (-40.0, -47.0, -41.0, -40.0, -41.0),
        },
        {"dead_spans": ((8.0, 8.6),)},  # a pause shorter than a second
    ],
)
def test_near_misses_are_not_problems(over):
    assert ra.problems(_report(**over)) == ()


def test_the_score_ranks_a_rumbling_clip_under_a_clean_one():
    rumble = _report(window_low_db=(-19.0, -20.0, -21.0, -19.5, -20.0))
    assert ra.sound_score(rumble) == 70
    assert ra.describe(ra.problems(rumble)) == "is mostly wind or handling rumble"


def test_the_gain_is_one_linear_step_held_under_the_peak_and_the_cap():
    assert ra.gain_db({"input_i": "-21.74", "input_tp": "-8.09"}) == 6.59  # peak-limited
    assert ra.gain_db({"input_i": "-18.0", "input_tp": "-12.0"}) == 4.0  # reaches -14 LUFS
    assert ra.gain_db({"input_i": "-9.0", "input_tp": "-0.2"}) == -5.0  # a hot reel comes down
    assert ra.gain_db({"input_i": "-39.0", "input_tp": "-30.0"}) == ra.MAX_GAIN_DB
    assert ra.gain_db({"input_i": "-inf", "input_tp": "-inf"}) == 0.0


def test_the_fix_is_a_rumble_cut_and_a_volume_never_a_dynamic_normaliser():
    af = ra.fix_filter(_report(), {"input_i": "-18.0", "input_tp": "-12.0"})
    assert af == "highpass=f=100:p=2,volume=4.00dB"
    for dynamic in ("loudnorm", "dynaudnorm", "compand", "acompressor"):
        assert dynamic not in af, "quiet passages are never lifted against loud ones"


def test_no_fix_without_sound_or_a_measurement():
    assert ra.fix_filter(_report(has_audio=False), {"input_i": "-18", "input_tp": "-9"}) is None
    assert ra.fix_filter(_report(), None) is None
    assert (
        ra.fix_filter(_report(integrated_lufs=-50.0), {"input_i": "-50", "input_tp": "-40"}) is None
    )


def test_a_failed_measurement_plans_a_plain_copy_and_says_why(tmp_path, monkeypatch):
    def run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, "", "moov atom not found")

    monkeypatch.setattr(subprocess, "run", run)
    plan = ra.plan_reel_audio(tmp_path / "broken.mp4")
    assert plan.audio_filter is None
    assert plan.evidence()["checked"] is False
    assert "moov atom not found" in plan.evidence()["error"]
    assert plan.problems == ()


# --- measuring (real ffmpeg) ----------------------------------------------


def _make(tmp_path: Path, name: str, audio_graph: str, seconds: float = 8.0) -> Path:
    out = tmp_path / name
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=black:s=320x568:d={seconds:g}",
    ]
    cmd += ["-f", "lavfi", "-i", audio_graph, "-shortest", "-c:v", "libx264"]
    cmd += ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(out)]
    subprocess.run(cmd, check=True)
    return out


# Pink noise stands in for outdoor sound: broadband, so the band under 150 Hz
# is a small share of it. Seeded: unseeded noise drew a wind_rumble reading on a
# CI run (PR #738), so the measure must see the same samples every run.
AMBIENCE = "anoisesrc=color=pink:amplitude=0.15:d=8:r=48000:seed=1"


@needs_ffmpeg
def test_clean_ambience_measures_clean(tmp_path):
    report = ra.measure_audio(_make(tmp_path, "clean.mp4", AMBIENCE))
    assert report.has_audio and len(report.window_db) >= 3
    assert ra.problems(report) == ()


@needs_ffmpeg
def test_low_rumble_is_found_as_wind(tmp_path):
    graph = "aevalsrc=0.6*sin(2*PI*45*t)+0.02*sin(2*PI*1000*t):d=8:s=48000"
    report = ra.measure_audio(_make(tmp_path, "rumble.mp4", graph))
    assert "wind_rumble" in ra.problems(report)


@needs_ffmpeg
def test_sound_that_stops_before_the_picture_is_found(tmp_path):
    graph = f"{AMBIENCE},volume=enable='gte(t,5)':volume=0"
    report = ra.measure_audio(_make(tmp_path, "cuts.mp4", graph))
    assert "sound_cuts_out" in ra.problems(report)
    assert report.dead_spans and report.dead_spans[-1][1] >= 7.5


@needs_ffmpeg
def test_a_clip_much_quieter_than_the_rest_is_found_as_uneven(tmp_path):
    graph = f"{AMBIENCE},volume=enable='between(t,3,6)':volume=0.02"
    report = ra.measure_audio(_make(tmp_path, "uneven.mp4", graph))
    assert "uneven_levels" in ra.problems(report)


@needs_ffmpeg
def test_hard_clipped_sound_is_found_as_distorted(tmp_path):
    graph = "aevalsrc=min(1\\,max(-1\\,3*sin(2*PI*440*t))):d=8:s=48000"
    report = ra.measure_audio(_make(tmp_path, "clipped.mp4", graph))
    assert "clipping" in ra.problems(report)


@needs_ffmpeg
def test_a_video_without_sound_is_reported_and_left_alone(tmp_path):
    out = tmp_path / "silent.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=320x568:d=2", str(out)],
        check=True,
    )
    plan = ra.plan_reel_audio(out)
    assert plan.problems == ("no_audio",) and plan.audio_filter is None


@needs_ffmpeg
def test_the_fixed_reel_lands_near_the_target_without_clipping(tmp_path):
    from gomoveshift.publishing import day_reels

    quiet = _make(tmp_path, "quiet.mp4", f"{AMBIENCE},volume=0.6")
    plan = ra.plan_reel_audio(quiet)
    assert plan.audio_filter and plan.audio_filter.startswith("highpass=f=100:p=2,volume=")
    gain = float(plan.audio_filter.rsplit("=", 1)[1].removesuffix("dB"))
    assert gain > 3, "a quiet reel is lifted"
    out = tmp_path / "fixed.mp4"
    day_reels.burn_site_text(quiet, out, "", plan.audio_filter)
    fixed = ra.measure_audio(out)
    before = plan.report.integrated_lufs
    assert fixed.integrated_lufs is not None and fixed.true_peak_db is not None and before
    assert fixed.true_peak_db <= ra.REEL_AUDIO_TP + 0.5, "the peak target holds"
    assert fixed.integrated_lufs <= ra.REEL_AUDIO_LUFS + 0.5
    # One gain: the reel rises by it (less the rumble the cut removed).
    assert abs(fixed.integrated_lufs - (before + gain)) <= 2.0
    assert fixed.lra is not None and plan.report.lra is not None
    assert abs(fixed.lra - plan.report.lra) <= 1.0, "the range is left as it was"


# --- the reel-audio command -----------------------------------------------


@needs_ffmpeg
def test_reel_audio_command_ranks_the_clean_clip_first(tmp_path, capsys):
    from gomoveshift.cli.parser import _build_parser as build_parser

    from gomoveshift.cli.handlers.reel_audio import cmd_reel_audio

    rumble = _make(tmp_path, "rumble.mp4", "aevalsrc=0.6*sin(2*PI*45*t):d=8:s=48000")
    clean = _make(tmp_path, "clean.mp4", AMBIENCE)
    args = build_parser().parse_args(["reel-audio", str(rumble), str(clean)])
    assert cmd_reel_audio(args) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("100") and "clean.mp4" in lines[0] and "sounds clean" in lines[0]
    assert "rumble.mp4" in lines[1] and "wind or handling rumble" in lines[1]


def test_reel_audio_command_says_which_file_it_could_not_measure(tmp_path, capsys):
    from gomoveshift.cli.parser import _build_parser as build_parser

    from gomoveshift.cli.handlers.reel_audio import cmd_reel_audio

    missing = tmp_path / "missing.mp4"
    args = build_parser().parse_args(["reel-audio", "--json", str(missing)])
    assert cmd_reel_audio(args) == 1
    (row,) = json.loads(capsys.readouterr().out)
    assert row["file"] == str(missing) and row["score"] is None and row["error"]
