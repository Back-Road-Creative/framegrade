"""Sound check and fix for reels that keep their own audio.

Day reels (``publishing.day_reels``) ship the owner's phone footage with its
original sound, so the sound is part of what makes a clip worth picking: the
owner's rule is to pick "the most interesting and the best looking one" by
content, sound, sharpness, brightness and colours. Until this module nothing
measured that sound. The 2026-11-30 Day 15 recap reel went out with its
loudest moment being wind rumble, a 38 dB drop between clips and its last 4 s
with no sound at all.

Three parts, all deterministic ffmpeg measurements and fixed thresholds:

* :func:`measure_audio` reads a file once per band and returns an
  :class:`AudioReport`: EBU R128 loudness, range and true peak, sample peak,
  RMS per 2 s window across the full band and below 150 Hz, and spans with no
  sound at all.
* :func:`problems` names what is wrong, :func:`sound_score` turns that into a
  0-100 score a clip pick can rank on, and :func:`describe` says it in words.
* :func:`fix_filter` is the ``-af`` for the reel's encode: a high-pass that
  cuts wind and handling rumble under :data:`RUMBLE_CUT_HZ`, then one *linear*
  gain toward :data:`REEL_AUDIO_LUFS`, held under :data:`REEL_AUDIO_TP`. One
  gain for the whole reel keeps the mix the owner heard: quiet passages are
  never lifted relative to loud ones (the same reason the day master never
  boosts cab audio, see ``loudnorm_measure.build_attenuate_filter``). Uneven
  levels and dropouts are therefore reported, not hidden; the cure for them
  is the clip pick, which ``gomoveshift reel-audio`` scores.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional, Sequence

# What a reel's sound is fixed toward. -14 LUFS integrated is where YouTube,
# Instagram and Facebook play short-form video back; -1.5 dBTP leaves room for
# their AAC re-encode without inter-sample clipping.
REEL_AUDIO_LUFS = -14.0
REEL_AUDIO_TP = -1.5
# Wind buffeting and handling rumble on a phone sit under ~150 Hz; a 2-pole
# high-pass at 100 Hz takes most of it and leaves voices and surf.
RUMBLE_CUT_HZ = 100
RUMBLE_BAND_HZ = 150
# Never lift a reel more than this, whatever it measures: a reel this far under
# target is quiet on purpose or has nothing to lift.
MAX_GAIN_DB = 12.0

WINDOW_S = 2.0
_SAMPLE_RATE = 48_000

# Thresholds. A window counts as heard above AUDIBLE_DB; the full band must
# be clearly louder than the band under RUMBLE_BAND_HZ, or rumble is what you
# hear. Between the loudest and quietest heard window, more than
# UNEVEN_SPREAD_DB means one clip is much louder than another.
AUDIBLE_DB = -45.0
RUMBLE_MARGIN_DB = 3.0
UNEVEN_SPREAD_DB = 25.0
NEAR_SILENT_LUFS = -40.0
# Clipping: more than this share of samples in volumedetect's 0 dB bin. An
# encoded file loses the flat tops (AAC rings past full scale instead), so the
# share of samples at full scale is what survives, not a run of equal samples.
CLIP_SHARE = 0.001
DEAD_DB = -80
DEAD_MIN_S = 1.0

PROBLEM_TEXT = {
    "no_audio": "has no sound track",
    "near_silent": "is almost silent",
    "clipping": "is distorted (clipped)",
    "wind_rumble": "is mostly wind or handling rumble",
    "uneven_levels": "jumps between loud and very quiet",
    "sound_cuts_out": "has stretches with no sound at all",
}
# What each problem takes off a 100 score.
_PENALTY = {
    "no_audio": 100,
    "near_silent": 60,
    "clipping": 35,
    "wind_rumble": 30,
    "uneven_levels": 20,
    "sound_cuts_out": 20,
}
# Problems a linear gain and a rumble cut leave in place.
UNFIXED = ("clipping", "uneven_levels", "sound_cuts_out", "near_silent")


@dataclass(frozen=True)
class AudioReport:
    has_audio: bool
    duration_s: float = 0.0
    integrated_lufs: Optional[float] = None
    lra: Optional[float] = None
    true_peak_db: Optional[float] = None
    peak_db: Optional[float] = None
    clipped_share: float = 0.0
    window_db: tuple[float, ...] = ()
    window_low_db: tuple[float, ...] = ()
    dead_spans: tuple[tuple[float, float], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict:
        return {k: _json_safe(v) for k, v in asdict(self).items()}


def _json_safe(value):
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


# ── parsing (pure) ──────────────────────────────────────────────────────

_FLOAT = r"(-?(?:\d+(?:\.\d+)?|inf))"


def _num(text: str) -> float:
    return float(text)


def parse_ebur128_summary(stderr: str) -> dict:
    """``I``, ``LRA`` and true ``Peak`` from the ebur128 summary block."""
    tail = stderr[stderr.rfind("Summary:") :] if "Summary:" in stderr else ""
    out: dict = {}
    for key, pattern in (
        ("integrated_lufs", rf"\bI:\s+{_FLOAT} LUFS"),
        ("lra", rf"\bLRA:\s+{_FLOAT} LU\b"),
        ("true_peak_db", rf"\bPeak:\s+{_FLOAT} dBFS"),
    ):
        match = re.search(pattern, tail)
        if match:
            out[key] = _num(match.group(1))
    return out


def parse_volumedetect(stderr: str) -> dict:
    """Sample peak and the share of samples at full scale (the 0 dB bin)."""
    # ffmpeg can print an empty first block (n_samples: 0) from a probe of the
    # graph; the measured one is the last.
    start = stderr.rfind("n_samples:")
    tail = stderr[start:] if start >= 0 else ""
    out: dict = {}
    total = re.match(r"n_samples:\s*(\d+)", tail)
    peak = re.search(rf"max_volume:\s*{_FLOAT} dB", tail)
    at_full = re.search(r"histogram_0db:\s*(\d+)", tail)
    if peak:
        out["peak_db"] = _num(peak.group(1))
    if total and int(total.group(1)) > 0:
        out["clipped_share"] = int(at_full.group(1)) / int(total.group(1)) if at_full else 0.0
    return out


def parse_window_rms(stderr: str) -> tuple[float, ...]:
    """Per-window RMS from ``ametadata=print`` lines, ``-inf`` for digital silence."""
    values = []
    for match in re.finditer(r"lavfi\.astats\.Overall\.RMS_level=(\S+)", stderr):
        try:
            value = float(match.group(1))
        except ValueError:
            continue
        values.append(-math.inf if value < -300 else value)
    return tuple(values)


def parse_silences(stderr: str, duration_s: float) -> tuple[tuple[float, float], ...]:
    """``silencedetect`` spans; a silence still open at the end runs to ``duration_s``."""
    spans = []
    start: Optional[float] = None
    for match in re.finditer(r"silence_(start|end): (-?\d+(?:\.\d+)?)", stderr):
        kind, at = match.group(1), max(0.0, float(match.group(2)))
        if kind == "start":
            start = at
        elif start is not None:
            spans.append((round(start, 2), round(at, 2)))
            start = None
    if start is not None and duration_s > start:
        spans.append((round(start, 2), round(duration_s, 2)))
    return tuple(spans)


# ── judging (pure) ──────────────────────────────────────────────────────


def _heard(window_db: Sequence[float]) -> list[float]:
    return [v for v in window_db if math.isfinite(v) and v > AUDIBLE_DB]


def problems(report: AudioReport) -> tuple[str, ...]:
    """What is wrong with the sound, in a fixed order, from fixed thresholds."""
    if not report.has_audio:
        return ("no_audio",)
    found = []
    loud = report.integrated_lufs
    if loud is None or not math.isfinite(loud) or loud < NEAR_SILENT_LUFS:
        found.append("near_silent")
    if report.clipped_share > CLIP_SHARE:
        found.append("clipping")
    pairs = zip(report.window_db, report.window_low_db)
    if any(
        math.isfinite(full)
        and full > AUDIBLE_DB
        and math.isfinite(low)
        and full - low < RUMBLE_MARGIN_DB
        for full, low in pairs
    ):
        found.append("wind_rumble")
    heard = _heard(report.window_db)
    quietest = min((v for v in report.window_db if math.isfinite(v)), default=None)
    if heard and quietest is not None and max(heard) - quietest > UNEVEN_SPREAD_DB:
        found.append("uneven_levels")
    if any(end - start >= DEAD_MIN_S for start, end in report.dead_spans):
        found.append("sound_cuts_out")
    return tuple(found)


def sound_score(report: AudioReport) -> int:
    """0-100: 100 is clean, even sound; each problem takes a fixed amount off."""
    return max(0, 100 - sum(_PENALTY[p] for p in problems(report)))


def describe(found: Sequence[str]) -> str:
    """``"is mostly wind or handling rumble; has stretches with no sound at all"``."""
    return "; ".join(PROBLEM_TEXT[p] for p in found) if found else "sounds clean"


def gain_db(measured: dict) -> float:
    """One linear gain toward :data:`REEL_AUDIO_LUFS`, held under the true-peak
    target and :data:`MAX_GAIN_DB`. ``measured`` is the loudnorm pass-1 stats of
    the rumble-cut audio. Lowers a hot reel as readily as it lifts a quiet one."""
    integrated = float(measured["input_i"])
    peak = float(measured["input_tp"])
    if not (math.isfinite(integrated) and math.isfinite(peak)):
        return 0.0
    gain = min(REEL_AUDIO_LUFS - integrated, REEL_AUDIO_TP - peak, MAX_GAIN_DB)
    return round(gain, 2)


def fix_filter(report: AudioReport, measured: Optional[dict]) -> Optional[str]:
    """The reel's ``-af``: rumble cut, then one linear gain. ``None`` (copy the
    sound as it is) when there is no sound to fix or it could not be measured."""
    if not report.has_audio or measured is None or "near_silent" in problems(report):
        return None
    return f"{rumble_cut()},volume={gain_db(measured):.2f}dB"


def rumble_cut() -> str:
    return f"highpass=f={RUMBLE_CUT_HZ}:p=2"


# ── measuring (ffmpeg) ──────────────────────────────────────────────────


def _ffmpeg_stderr(path: Path, audio_filter: str, timeout_s: float) -> str:
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn"]
    cmd += ["-af", audio_filter, "-f", "null", "-"]
    proc = subprocess.run(  # noqa: S603 - fixed argv
        cmd, capture_output=True, text=True, timeout=timeout_s
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"ffmpeg audio measure failed (rc={proc.returncode}): {proc.stderr[-400:]}"
        )
    return proc.stderr


def _probe(path: Path, timeout_s: float) -> tuple[bool, float]:
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type"]
    cmd += ["-of", "json", str(path)]
    proc = subprocess.run(  # noqa: S603 - fixed argv
        cmd, capture_output=True, text=True, timeout=timeout_s
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed (rc={proc.returncode}): {proc.stderr[-400:]}")
    doc = json.loads(proc.stdout or "{}")
    has_audio = any(s.get("codec_type") == "audio" for s in doc.get("streams", []))
    try:
        duration = float(doc.get("format", {}).get("duration", 0.0))
    except (TypeError, ValueError):
        duration = 0.0
    return has_audio, duration


def _windows(prefix: str) -> str:
    n = int(WINDOW_S * _SAMPLE_RATE)
    head = f"{prefix}," if prefix else ""
    return (
        f"{head}aresample={_SAMPLE_RATE},asetnsamples=n={n}:p=0,"
        "astats=metadata=1:reset=1,ametadata=mode=print:key=lavfi.astats.Overall.RMS_level"
    )


def measure_audio(path: Path, timeout_s: float = 300.0) -> AudioReport:
    """Measure ``path``'s sound. Raises ``RuntimeError`` when ffmpeg fails."""
    path = Path(path)
    has_audio, duration = _probe(path, timeout_s)
    if not has_audio:
        return AudioReport(has_audio=False, duration_s=duration)
    overall = _ffmpeg_stderr(
        path,
        f"ebur128=peak=true,silencedetect=n={DEAD_DB}dB:d={DEAD_MIN_S:g},volumedetect",
        timeout_s,
    )
    full = parse_window_rms(_ffmpeg_stderr(path, _windows(""), timeout_s))
    low_band = f"lowpass=f={RUMBLE_BAND_HZ},lowpass=f={RUMBLE_BAND_HZ}"
    low = parse_window_rms(_ffmpeg_stderr(path, _windows(low_band), timeout_s))
    loudness = parse_ebur128_summary(overall)
    peaks = parse_volumedetect(overall)
    return AudioReport(
        has_audio=True,
        duration_s=duration,
        integrated_lufs=loudness.get("integrated_lufs"),
        lra=loudness.get("lra"),
        true_peak_db=loudness.get("true_peak_db"),
        peak_db=peaks.get("peak_db"),
        clipped_share=round(peaks.get("clipped_share", 0.0), 6),
        window_db=full,
        window_low_db=low,
        dead_spans=parse_silences(overall, duration),
    )


def measure_for_fix(path: Path, timeout_s: float = 300.0) -> Optional[dict]:
    """loudnorm pass-1 stats of ``path``'s sound after the rumble cut, or ``None``."""
    from .loudnorm_measure import parse_loudnorm_stats

    stderr = _ffmpeg_stderr(
        Path(path),
        f"{rumble_cut()},loudnorm=I={REEL_AUDIO_LUFS:g}:TP={REEL_AUDIO_TP:g}:print_format=json",
        timeout_s,
    )
    try:
        return parse_loudnorm_stats(stderr)
    except json.JSONDecodeError:
        return None


@dataclass(frozen=True)
class AudioPlan:
    """What a reel encode does with the sound, and why."""

    report: AudioReport
    audio_filter: Optional[str]
    error: str = ""

    @property
    def problems(self) -> tuple[str, ...]:
        return problems(self.report) if not self.error else ()

    @property
    def unfixed(self) -> tuple[str, ...]:
        return tuple(p for p in self.problems if p in UNFIXED)

    def evidence(self) -> dict:
        if self.error:
            return {"checked": False, "error": self.error, "filter": None}
        return {
            "checked": True,
            "problems": list(self.problems),
            "unfixed": list(self.unfixed),
            "score": sound_score(self.report),
            "filter": self.audio_filter,
            "measured": self.report.to_dict(),
        }


def plan_reel_audio(path: Path) -> AudioPlan:
    """Measure ``path`` and decide its fix. Never raises: a failed measurement
    plans a plain copy and says why, so a reel is never held over its sound."""
    try:
        report = measure_audio(path)
        measured = measure_for_fix(path) if report.has_audio else None
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        return AudioPlan(AudioReport(has_audio=False), None, error=str(exc)[:300])
    return AudioPlan(report, fix_filter(report, measured))
