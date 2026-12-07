"""Stabilise / deflicker pass.

Two independent ffmpeg passes, each gated separately because they depend on
build-time filters that not every ffmpeg build has:

  * **Deflicker** — single-pass ffmpeg ``deflicker`` filter.
  * **Stabilise** — two-pass ``vidstabdetect`` / ``vidstabtransform``
    (libvidstab). Absent from many ffmpeg builds
    (check with ``ffmpeg -filters``). Requesting it
    when it's missing raises ``StabilizeUnavailableError`` — this module must
    never silently pass the input through unstabilised, which would look
    identical to a successful no-op stabilise to anything downstream.

Each pass is gated on a measurement and the output only replaces the input when
it measurably improved. Deflicker is judged on per-frame luminance jitter
(``measure_luma_jitter`` / ``gate_on_jitter``). Stabilise is judged on camera
motion (``judge_stabilisation``): shake residual must drop and black borders
stay small, because a translating image keeps its mean luma and luma jitter
cannot see shake. A pass that fails its gate is discarded and the caller is told
why — never a silent pass-through of a filter that made things worse.

``apply_picture_steps`` is the drive-path entry (``--stabilize`` /
``--deflicker`` via ``day_master_encoder.encode_day_master``); see
``docs/pipeline/142-stabilise-and-deflicker.md``.
"""

from __future__ import annotations

import json
import logging
import re
import statistics
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Union

logger = logging.getLogger(__name__)

StrPath = Union[str, Path]

# Pixel formats libx265 takes as-is. An input outside this set (hardware
# surface formats, full-range ``yuvj``) is written as the long-form 10-bit
# format instead: a depth never lower than the master's own.
_X265_PIX_FMTS = frozenset(
    {
        "yuv420p",
        "yuv422p",
        "yuv444p",
        "yuv420p10le",
        "yuv422p10le",
        "yuv444p10le",
        "yuv420p12le",
        "yuv422p12le",
        "yuv444p12le",
    }
)
# libx265 in this ffmpeg writes only the matrix and range from ``-colorspace`` /
# ``-color_range``; primaries and transfer reach the bitstream only through
# ``-x265-params``. Values both ffmpeg and x265 spell the same way:
_X265_PRIMARIES = frozenset(
    {"bt709", "bt470m", "bt470bg", "smpte170m", "smpte240m", "film", "bt2020", "smpte428"}
    | {"smpte431", "smpte432"}
)
_X265_TRANSFERS = frozenset(
    {"bt709", "bt470m", "bt470bg", "smpte170m", "smpte240m", "linear", "log100", "log316"}
    | {"iec61966-2-4", "bt1361e", "iec61966-2-1", "bt2020-10", "bt2020-12", "smpte2084"}
    | {"smpte428", "arib-std-b67"}
)
_X265_MATRICES = frozenset(
    {"gbr", "bt709", "fcc", "bt470bg", "smpte170m", "smpte240m", "ycgco", "bt2020nc"}
    | {"bt2020c", "smpte2085", "chroma-derived-nc", "chroma-derived-c", "ictcp"}
)
_UNSET_TAGS = frozenset({"", "unknown", "unspecified", "reserved"})

DEFLICKER_FILTER = "deflicker"
VIDSTABDETECT_FILTER = "vidstabdetect"
VIDSTABTRANSFORM_FILTER = "vidstabtransform"

#: Named reason for the vidstab refusal (never a
#: silent pass-through). Kept as a module constant so callers/tests can match
#: on it instead of a free-floating string literal.
VIDSTAB_MISSING_REASON = "ffmpeg built without libvidstab"

_FFMPEG_TIMEOUT_S = 10
_ENCODE_TIMEOUT_S = 600
_MEASURE_TIMEOUT_S = 120


class StabilizeUnavailableError(RuntimeError):
    """Raised when a vidstab pass is requested but this ffmpeg build lacks it.

    Callers that want "stabilise if possible, else skip" must catch this
    explicitly and choose a fallback (e.g. deflicker-only) — the module itself
    never degrades a stabilise request into a no-op.
    """


@dataclass(frozen=True)
class FfmpegFilterCapabilities:
    """The set of ffmpeg filter names this build has registered."""

    available: frozenset

    @property
    def has_deflicker(self) -> bool:
        return DEFLICKER_FILTER in self.available

    @property
    def has_vidstab(self) -> bool:
        return VIDSTABDETECT_FILTER in self.available and VIDSTABTRANSFORM_FILTER in self.available


def probe_ffmpeg_filters(
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    *,
    ffmpeg_bin: str = "ffmpeg",
) -> FfmpegFilterCapabilities:
    """Run ``ffmpeg -filters`` once and parse the registered filter names.

    Mirrors ``cli.handlers.doctor.check_ffmpeg_filters``'s parse (the filter
    name is the second whitespace-delimited token of each row) but returns
    the full capability set rather than a pass/fail against a hand-listed
    subset — this module needs to know WHICH of deflicker/vidstab it has, not
    just whether a fixed list is satisfied.
    """
    result = run(
        [ffmpeg_bin, "-filters"], capture_output=True, text=True, timeout=_FFMPEG_TIMEOUT_S
    )
    available = set()
    for raw_line in result.stdout.splitlines():
        parts = raw_line.split()
        # Filter list rows look like: " T.. scale   V->V  Scale the input video."
        if len(parts) >= 2:
            available.add(parts[1])
    return FfmpegFilterCapabilities(frozenset(available))


def require_vidstab(capabilities: FfmpegFilterCapabilities) -> None:
    """Refuse with a named reason when this ffmpeg build lacks vidstab.

    Never returns a "degraded but okay" value — the whole point is that a
    stabilise request either gets real stabilisation or a loud refusal, not a
    quiet pass-through.
    """
    if not capabilities.has_vidstab:
        raise StabilizeUnavailableError(VIDSTAB_MISSING_REASON)


@dataclass(frozen=True)
class StreamSpec:
    """Pixel format and colour tags of an input's first video stream."""

    pix_fmt: str = ""
    color_range: str = ""
    color_space: str = ""
    color_primaries: str = ""
    color_transfer: str = ""
    height: int = 0


def nvenc_available() -> bool:
    """True when the hardware HEVC encoder works, the same probe the day master uses.

    ``color_filters.detect_nvenc`` raises on a missing GPU; the picture-step
    intermediate may fall back to x265 instead, so that is read as ``False``.
    """
    from .color_filters import NVENCUnavailableError, detect_nvenc

    try:
        return bool(detect_nvenc())
    except NVENCUnavailableError:
        return False


def probe_stream_spec(
    path: StrPath,
    *,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ffprobe_bin: str = "ffprobe",
) -> StreamSpec:
    """ffprobe ``path`` for the pixel format and colour tags the intermediate must keep.

    A failed or unparseable probe returns an empty spec (logged): the argv then
    falls back to the 10-bit long-form format and writes no tags, rather than
    guessing the input's.
    """
    argv = [
        ffprobe_bin,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=pix_fmt,height,color_range,color_space,color_primaries,color_transfer",
        "-of",
        "json",
        str(path),
    ]
    try:
        res = run(argv, capture_output=True, text=True, timeout=_FFMPEG_TIMEOUT_S * 3)
        if res.returncode != 0:
            raise ValueError(f"ffprobe rc={res.returncode}")
        stream = json.loads(res.stdout)["streams"][0]
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
    ) as exc:
        logger.warning("could not probe %s for pixel format / colour tags: %s", path, exc)
        return StreamSpec()
    return StreamSpec(
        pix_fmt=str(stream.get("pix_fmt", "")),
        color_range=str(stream.get("color_range", "")),
        color_space=str(stream.get("color_space", "")),
        color_primaries=str(stream.get("color_primaries", "")),
        color_transfer=str(stream.get("color_transfer", "")),
        height=int(stream.get("height") or 0),
    )


def _nvenc_video_args(spec: StreamSpec) -> list:
    """hevc_nvenc args from the long-form NVENC constants (no ``-r``: keep input timing)."""
    from . import encoding_constants as ec

    eight_bit = spec.pix_fmt == "yuv420p"  # the one 8-bit layout NVENC takes as-is
    if spec.height >= 2160:
        target = ec.LONGFORM_MIN_BITRATE_4K
    elif spec.height >= 1080:
        target = ec.LONGFORM_MIN_BITRATE_1080P
    else:
        target = 5000
    return [
        "-c:v",
        "hevc_nvenc",
        "-preset",
        ec.LONGFORM_NVENC_PRESET,
        "-tune",
        "hq",
        "-rc",
        "vbr",
        "-cq",
        str(ec.LONGFORM_NVENC_CQ),
        "-profile:v",
        "main" if eight_bit else ec.LONGFORM_PROFILE,
        "-pix_fmt",
        "yuv420p" if eight_bit else "p010le",
        # CQ alone is capped by NVENC's default bitrate; same soft floors as the master encode
        "-b:v",
        f"{target}k",
        "-maxrate",
        f"{int(target * ec.LONGFORM_MAXRATE_RATIO)}k",
        "-bufsize",
        f"{int(target * ec.LONGFORM_BUFSIZE_RATIO)}k",
    ]


def intermediate_video_args(spec: StreamSpec | None = None, *, has_nvenc: bool = False) -> list:
    """Explicit ``-c:v`` / quality / ``-pix_fmt`` / colour-tag args for an intermediate.

    Encoder selection follows ``color_filters.get_encoding_args``: hevc_nvenc
    (``LONGFORM_NVENC_*``, main10 ``p010le``) when ``has_nvenc``, else libx265
    at the long-form CRF and preset. The pixel format keeps the input's depth
    (10-bit stays 10-bit); the colour range / matrix / primaries / transfer
    are copied from the probe, and a tag the input does not carry is left
    unwritten rather than invented. No ``-r``: the input's timing is kept.
    """
    from . import encoding_constants as ec

    spec = spec or StreamSpec()
    if has_nvenc:
        args = _nvenc_video_args(spec)
        return args + _color_flags(spec)
    pix_fmt = spec.pix_fmt if spec.pix_fmt in _X265_PIX_FMTS else ec.LONGFORM_PIX_FMT
    args = [
        "-c:v",
        "libx265",
        "-preset",
        ec.LONGFORM_PRESET,
        "-crf",
        str(ec.LONGFORM_CRF),
        "-pix_fmt",
        pix_fmt,
    ]
    if pix_fmt == ec.LONGFORM_PIX_FMT:
        args += ["-profile:v", ec.LONGFORM_PROFILE]
    args += _color_flags(spec)
    vui = [
        f"{key}={value}"
        for key, value, known in (
            ("colorprim", spec.color_primaries, _X265_PRIMARIES),
            ("transfer", spec.color_transfer, _X265_TRANSFERS),
            ("colormatrix", spec.color_space, _X265_MATRICES),
        )
        if value in known
    ]
    if vui:
        args += ["-x265-params", ":".join(vui)]
    return args


def _color_flags(spec: StreamSpec) -> list:
    args: list = []
    for flag, value in (
        ("-color_range", spec.color_range),
        ("-colorspace", spec.color_space),
        ("-color_primaries", spec.color_primaries),
        ("-color_trc", spec.color_transfer),
    ):
        if value.strip().lower() not in _UNSET_TAGS:
            args += [flag, value]
    return args


def build_deflicker_argv(
    input_path: StrPath,
    output_path: StrPath,
    *,
    mode: str = "pm",
    size: int = 5,
    ffmpeg_bin: str = "ffmpeg",
    stream: StreamSpec | None = None,
    has_nvenc: bool = False,
) -> list:
    """argv for a single-pass ``deflicker`` re-encode (explicit codec, depth, tags)."""
    filter_expr = f"deflicker=mode={mode}:size={size}"
    return [
        ffmpeg_bin,
        "-y",
        "-i",
        str(input_path),
        "-vf",
        filter_expr,
        *intermediate_video_args(stream, has_nvenc=has_nvenc),
        "-c:a",
        "copy",
        str(output_path),
    ]


def build_vidstabdetect_argv(
    input_path: StrPath,
    transforms_path: StrPath,
    capabilities: FfmpegFilterCapabilities,
    *,
    shakiness: int = 5,
    accuracy: int = 15,
    ffmpeg_bin: str = "ffmpeg",
) -> list:
    """argv for vidstab pass 1 (motion analysis, writes the transforms file).

    Raises ``StabilizeUnavailableError`` up front — refusing to hand back an
    argv that would just fail at ffmpeg's filter-graph parse with a much less
    legible error.
    """
    require_vidstab(capabilities)
    filter_expr = (
        f"vidstabdetect=shakiness={shakiness}:accuracy={accuracy}:result={transforms_path}"
    )
    return [
        ffmpeg_bin,
        "-y",
        "-i",
        str(input_path),
        "-vf",
        filter_expr,
        "-f",
        "null",
        "-",
    ]


def build_vidstabtransform_argv(
    input_path: StrPath,
    transforms_path: StrPath,
    output_path: StrPath,
    capabilities: FfmpegFilterCapabilities,
    *,
    smoothing: int = 10,
    zoom: float = 0,
    ffmpeg_bin: str = "ffmpeg",
    stream: StreamSpec | None = None,
    has_nvenc: bool = False,
) -> list:
    """argv for vidstab pass 2 (applies the transforms from pass 1; explicit codec, depth, tags)."""
    require_vidstab(capabilities)
    filter_expr = f"vidstabtransform=input={transforms_path}:smoothing={smoothing}:zoom={zoom}"
    return [
        ffmpeg_bin,
        "-y",
        "-i",
        str(input_path),
        "-vf",
        filter_expr,
        *intermediate_video_args(stream, has_nvenc=has_nvenc),
        "-c:a",
        "copy",
        str(output_path),
    ]


_YAVG_RE = re.compile(r"lavfi\.signalstats\.YAVG=([0-9.]+)")


def measure_luma_jitter(
    path: StrPath,
    *,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ffmpeg_bin: str = "ffmpeg",
) -> float:
    """Std of frame-to-frame mean-luma deltas, via ``signalstats``.

    Runs ``ffmpeg -vf signalstats -f null -`` and parses
    ``lavfi.signalstats.YAVG=<value>`` off stderr (one per frame), then
    returns the population std of the deltas between consecutive frames'
    YAVG. A flickering clip has large deltas and a high std; a stable clip
    doesn't.
    """
    argv = [
        ffmpeg_bin,
        "-i",
        str(path),
        "-vf",
        # signalstats alone only attaches per-frame metadata; metadata=print
        # is what actually emits "lavfi.signalstats.YAVG=..." lines to stderr.
        "signalstats,metadata=print",
        "-f",
        "null",
        "-",
    ]
    result = run(argv, capture_output=True, text=True, timeout=_MEASURE_TIMEOUT_S)
    means = [float(m.group(1)) for m in _YAVG_RE.finditer(result.stderr)]
    if len(means) < 2:
        raise ValueError(
            f"could not measure luma jitter for {path}: "
            f"only {len(means)} YAVG samples parsed from ffmpeg stderr"
        )
    deltas = [b - a for a, b in zip(means, means[1:])]
    return statistics.pstdev(deltas)


@dataclass(frozen=True)
class JitterGateResult:
    """Outcome of gating a stabilise/deflicker output on measured jitter."""

    input_jitter: float
    output_jitter: float
    passed: bool
    reason: str = ""


def gate_on_jitter(input_jitter: float, output_jitter: float) -> JitterGateResult:
    """Keep the output only if its measured jitter dropped below the input's."""
    if output_jitter < input_jitter:
        return JitterGateResult(input_jitter, output_jitter, True)
    reason = (
        f"output jitter {output_jitter:.4f} did not drop below input jitter "
        f"{input_jitter:.4f}; discarding stabilised output"
    )
    return JitterGateResult(input_jitter, output_jitter, False, reason)


def run_deflicker(
    input_path: StrPath,
    output_path: StrPath,
    *,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ffmpeg_bin: str = "ffmpeg",
    mode: str = "pm",
    size: int = 5,
    has_nvenc: bool = False,
) -> JitterGateResult:
    """Run the deflicker pass and gate the result on measured luma jitter.

    The gate runs before the output replaces anything: on failure,
    ``output_path`` is unlinked so the caller can never mistake a
    jitter-worsening encode for a kept result.
    """
    argv = build_deflicker_argv(
        input_path,
        output_path,
        mode=mode,
        size=size,
        ffmpeg_bin=ffmpeg_bin,
        stream=probe_stream_spec(input_path, run=run),
        has_nvenc=has_nvenc,
    )
    result = run(argv, capture_output=True, text=True, timeout=_ENCODE_TIMEOUT_S)
    if result.returncode != 0:
        raise RuntimeError(
            f"deflicker encode failed (rc={result.returncode}): {result.stderr[-2000:]}"
        )
    input_jitter = measure_luma_jitter(input_path, run=run, ffmpeg_bin=ffmpeg_bin)
    output_jitter = measure_luma_jitter(output_path, run=run, ffmpeg_bin=ffmpeg_bin)
    gate = gate_on_jitter(input_jitter, output_jitter)
    if not gate.passed:
        Path(output_path).unlink(missing_ok=True)
        logger.warning("deflicker output discarded: %s", gate.reason)
    return gate


# --- Stabilise judge: camera motion, not luma ---------------------------------
# A translating image keeps the same per-frame mean, so luma jitter cannot see
# camera shake. The stabilise step is judged on the shake residual instead: per
# consecutive frame pair the global translation (phase correlation on small grey
# frames), accumulated into a camera trajectory; the shake is that trajectory
# minus its own smoothed version, so a deliberate pan or turn is not shake.
MOTION_FRAME_W = 160  # decode size; shake is measured in pixels of this frame
MOTION_FRAME_H = 90
MOTION_MAX_FRAMES = 240  # consecutive frames from the start (8-10 s of footage)
MOTION_MIN_FRAMES = 8
# Moving-average window (frames) that defines "intentional" motion. ~0.5 s at
# 30 fps: slower than a hand tremor, faster than a pan.
MOTION_SMOOTH_WINDOW = 15
# Keep only when output residual <= input residual * this (a 25% cut at least).
MOTION_MAX_RESIDUAL_RATIO = 0.75
# An input already steadier than this (px RMS at 160 px wide) has nothing to fix.
MOTION_MIN_INPUT_RESIDUAL = 0.3
# Pace unevenness: RMS (px per frame, at MOTION_FRAME_W) of the difference between
# the camera's speed once jitter is smoothed away (MOTION_SMOOTH_WINDOW) and its
# speed over a long window (MOTION_PACE_WINDOW, ~2 s at 30 fps). A constant-speed
# pan or a static camera scores ~0; a pan that surges and eases scores high.
MOTION_PACE_WINDOW = 61
# An input whose pace is more even than this (px/frame) has no pan to even out.
# Set from synthetic surges (a 1 -> 4 px/frame surge scores ~1.0; a constant pan
# ~0.01); not yet calibrated on real footage, tune from the recorded input_pace.
MOTION_MIN_INPUT_PACE = 0.25
# Black edge band: outer fraction of each side, and the luma at or below which a
# pixel counts as black. Output coverage above the bound means the stabiliser
# zoomed too little and exposed its fill.
MOTION_BORDER_BAND = 0.10
MOTION_BLACK_LEVEL = 16
MOTION_MAX_BORDER_COVERAGE = 0.05


def read_grey_frames(
    path: StrPath,
    *,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ffmpeg_bin: str = "ffmpeg",
    max_frames: int = MOTION_MAX_FRAMES,
):
    """First ``max_frames`` consecutive frames as small grey uint8 arrays (ffmpeg pipe)."""
    import numpy as np

    argv = [
        ffmpeg_bin,
        "-v",
        "error",
        "-i",
        str(path),
        "-frames:v",
        str(max_frames),
        "-vf",
        f"scale={MOTION_FRAME_W}:{MOTION_FRAME_H}",
        "-pix_fmt",
        "gray",
        "-f",
        "rawvideo",
        "-",
    ]
    result = run(argv, capture_output=True, timeout=_MEASURE_TIMEOUT_S)
    if result.returncode != 0:
        raise RuntimeError(f"frame decode failed for {path} (rc={result.returncode})")
    size = MOTION_FRAME_W * MOTION_FRAME_H
    raw = result.stdout
    count = len(raw) // size
    return [
        np.frombuffer(raw, dtype=np.uint8, count=size, offset=i * size).reshape(
            MOTION_FRAME_H, MOTION_FRAME_W
        )
        for i in range(count)
    ]


def _camera_trajectory(frames, what: str):
    """Running sum of per-pair phase-correlation shifts: an (n - 1, 2) camera path."""
    import cv2
    import numpy as np

    if len(frames) < MOTION_MIN_FRAMES:
        raise ValueError(f"need {MOTION_MIN_FRAMES} frames to measure {what}, got {len(frames)}")
    grey = [np.asarray(f, dtype=np.float32) for f in frames]
    window = cv2.createHanningWindow((grey[0].shape[1], grey[0].shape[0]), cv2.CV_32F)
    steps = [cv2.phaseCorrelate(a, b, window)[0] for a, b in zip(grey, grey[1:])]
    return np.cumsum(np.asarray(steps, dtype=np.float64), axis=0)


def shake_residual(frames) -> float:
    """RMS (px) of the camera trajectory's deviation from its smoothed self.

    Translation only (rotation is not measured). The trajectory is the running
    sum of per-pair phase-correlation shifts; the smoothed version is a moving
    average with odd-reflected edges, so a constant-velocity pan has ~0 residual.
    """
    import numpy as np

    traj = _camera_trajectory(frames, "shake")
    smooth = moving_average(traj, MOTION_SMOOTH_WINDOW)
    return float(np.sqrt(np.mean(np.sum((traj - smooth) ** 2, axis=1))))


def pace_unevenness(frames) -> float:
    """RMS (px/frame) of how far the camera's speed strays from its long-run speed.

    Shake residual only sees fast jitter, so a pan the camera operator rushed in
    spots reads as steady. Here the trajectory is smoothed over the short jitter
    window and over the long :data:`MOTION_PACE_WINDOW`; the speed of each is the
    frame-to-frame step, and the RMS of their difference is the surge. A
    constant-speed pan and a static camera both score ~0.

    The score is the worst :data:`MOTION_PACE_WINDOW`-long stretch, not the whole
    clip: an operator rushes a pan for a second or two, and a whole-clip RMS would
    water that rush down by the length of the steady footage around it.
    """
    import numpy as np

    traj = _camera_trajectory(frames, "pace")
    quick = np.diff(moving_average(traj, MOTION_SMOOTH_WINDOW), axis=0)
    slow = np.diff(moving_average(traj, MOTION_PACE_WINDOW), axis=0)
    err = np.sum((quick - slow) ** 2, axis=1)
    span = min(MOTION_PACE_WINDOW, len(err))
    worst = np.max(np.convolve(err, np.ones(span) / span, mode="valid"))
    return float(np.sqrt(worst))


def border_coverage(frames) -> float:
    """Mean fraction of the outer edge band that is near-black."""
    import numpy as np

    fractions = []
    for f in frames:
        a = np.asarray(f)
        h, w = a.shape
        bh, bw = max(1, int(h * MOTION_BORDER_BAND)), max(1, int(w * MOTION_BORDER_BAND))
        band = np.ones(a.shape, dtype=bool)
        band[bh:-bh, bw:-bw] = False
        fractions.append(float(np.mean(a[band] <= MOTION_BLACK_LEVEL)))
    return float(np.mean(fractions))


@dataclass(frozen=True)
class MotionGateResult:
    """Outcome of judging a stabilise output on camera motion.

    ``trigger`` names the measure that said the input needed work: ``"jitter"``,
    ``"pace"``, ``"jitter+pace"``, or ``""`` when the input was already steady.
    """

    input_residual: float
    output_residual: float
    border_coverage: float
    passed: bool
    reason: str = ""
    input_pace: float = 0.0
    output_pace: float = 0.0
    trigger: str = ""


def gate_on_motion(
    input_residual: float,
    output_residual: float,
    coverage: float,
    input_pace: float = 0.0,
    output_pace: float = 0.0,
) -> MotionGateResult:
    """Keep the output only when each measure that called for work dropped enough
    and borders stayed small. Work is called for when jitter is at least
    :data:`MOTION_MIN_INPUT_RESIDUAL` OR pace unevenness is at least
    :data:`MOTION_MIN_INPUT_PACE`."""
    jitter = input_residual >= MOTION_MIN_INPUT_RESIDUAL
    pace = input_pace >= MOTION_MIN_INPUT_PACE
    trigger = "+".join(n for n, on in (("jitter", jitter), ("pace", pace)) if on)
    reasons = []
    if not trigger:
        reasons.append(
            f"input shake residual {input_residual:.3f}px is below "
            f"{MOTION_MIN_INPUT_RESIDUAL}px and pace unevenness {input_pace:.3f}px/frame is "
            f"below {MOTION_MIN_INPUT_PACE}px/frame; nothing to stabilise"
        )
    if jitter and output_residual > input_residual * MOTION_MAX_RESIDUAL_RATIO:
        reasons.append(
            f"shake residual {output_residual:.3f}px did not drop to "
            f"{MOTION_MAX_RESIDUAL_RATIO:.0%} of input {input_residual:.3f}px"
        )
    if pace and output_pace > input_pace * MOTION_MAX_RESIDUAL_RATIO:
        reasons.append(
            f"pace unevenness {output_pace:.3f}px/frame did not drop to "
            f"{MOTION_MAX_RESIDUAL_RATIO:.0%} of input {input_pace:.3f}px/frame"
        )
    if coverage > MOTION_MAX_BORDER_COVERAGE:
        reasons.append(f"black border coverage {coverage:.3f} exceeds {MOTION_MAX_BORDER_COVERAGE}")
    if not reasons:
        reason = f"input needed work on {trigger.replace('+', ' and ')}"
        return MotionGateResult(
            input_residual, output_residual, coverage, True, reason,
            input_pace, output_pace, trigger,
        )  # fmt: skip
    reason = "; ".join(reasons) + "; discarding stabilised output"
    return MotionGateResult(
        input_residual, output_residual, coverage, False, reason, input_pace, output_pace, trigger
    )


def judge_stabilisation(
    input_path: StrPath,
    output_path: StrPath,
    *,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ffmpeg_bin: str = "ffmpeg",
    read_frames: Callable[..., list] = read_grey_frames,
) -> MotionGateResult:
    """Measure shake residual and pace unevenness (input and output) and output border
    coverage, then gate."""
    before = read_frames(input_path, run=run, ffmpeg_bin=ffmpeg_bin)
    after = read_frames(output_path, run=run, ffmpeg_bin=ffmpeg_bin)
    return gate_on_motion(
        shake_residual(before),
        shake_residual(after),
        border_coverage(after),
        pace_unevenness(before),
        pace_unevenness(after),
    )


@dataclass(frozen=True)
class PictureStepsResult:
    """Path to grade (``src`` when nothing was kept) plus the record of what ran."""

    path: Path
    record: dict


def _step_record(gate: JitterGateResult) -> dict:
    return {
        "input_jitter": gate.input_jitter,
        "output_jitter": gate.output_jitter,
        "kept": gate.passed,
    }


def apply_picture_steps(
    src: StrPath,
    out_dir: StrPath,
    stem: str,
    *,
    deflicker: bool,
    stabilize: bool,
    capabilities: FfmpegFilterCapabilities | None = None,
    run: Callable[..., subprocess.CompletedProcess] | None = None,
    has_nvenc: bool = False,
) -> PictureStepsResult:
    """Deflicker then stabilise ``src`` into ``out_dir``; never raises.

    Deflicker is gated on luma jitter, stabilise on camera motion: a discarded (or failed) step
    deletes its output and the chain continues with the previous input. The
    returned ``record`` carries ``deflicker_applied`` / ``stabilize_applied``
    plus per-step jitter numbers. Intermediates other than the returned path
    are removed; the caller owns removing the returned path when it is not
    ``src``.
    """
    run = run or subprocess.run
    out_dir = Path(out_dir)
    current = Path(src)
    record: dict = {"deflicker_applied": False, "stabilize_applied": False, "steps": {}}

    if deflicker:
        out = out_dir / f"{stem}.deflicker.mp4"
        try:
            gate = run_deflicker(current, out, run=run, has_nvenc=has_nvenc)
        except Exception as exc:  # encode / measure failure: keep the input
            out.unlink(missing_ok=True)
            logger.warning("deflicker failed, continuing with input: %s", exc)
            record["steps"]["deflicker"] = {"kept": False, "error": str(exc)}
        else:
            record["steps"]["deflicker"] = _step_record(gate)
            if gate.passed:
                current = out
                record["deflicker_applied"] = True

    if stabilize:
        out = out_dir / f"{stem}.stabilize.mp4"
        trf = out_dir / f"{stem}.stabilize.trf"
        try:
            caps = capabilities if capabilities is not None else probe_ffmpeg_filters()
            for argv in (
                build_vidstabdetect_argv(current, trf, caps),
                build_vidstabtransform_argv(
                    current,
                    trf,
                    out,
                    caps,
                    stream=probe_stream_spec(current, run=run),
                    has_nvenc=has_nvenc,
                ),
            ):
                res = run(argv, capture_output=True, text=True, timeout=_ENCODE_TIMEOUT_S)
                if res.returncode != 0:
                    raise RuntimeError(f"vidstab rc={res.returncode}: {res.stderr[-2000:]}")
            gate = judge_stabilisation(current, out, run=run)
        except Exception as exc:
            out.unlink(missing_ok=True)
            logger.warning("stabilise failed, continuing with input: %s", exc)
            record["steps"]["stabilize"] = {"kept": False, "error": str(exc)}
        else:
            record["steps"]["stabilize"] = {
                "input_residual": gate.input_residual,
                "output_residual": gate.output_residual,
                "border_coverage": gate.border_coverage,
                "kept": gate.passed,
            }
            if gate.passed:
                if current != Path(src):
                    current.unlink(missing_ok=True)
                current = out
                record["stabilize_applied"] = True
            else:
                out.unlink(missing_ok=True)
                logger.warning("stabilise output discarded: %s", gate.reason)
        finally:
            trf.unlink(missing_ok=True)

    return PictureStepsResult(current, record)


# --- One phone clip (a day reel): stabilised with OpenCV, judged ------------------
#
# Feature tracking (Shi-Tomasi corners, pyramidal Lucas-Kanade), one partial affine
# (shift and roll) per frame pair, the camera path smoothed by a centred moving
# average, and each frame warped by the difference inside a small zoom so no edge
# is ever empty. Chosen over vidstab by the enhance/stabilise benchmark
# (``tools/bench_enhance.py`` on bench/enhance-stabilize: on shaken 720p clips a
# true residual of 1.16 px and 0.041 deg of roll against vidstab's 1.93 px and
# 0.072 deg), and it needs no libvidstab. Unlike the benchmark it streams: motion is
# tracked on a grey decode at most ``CLIP_ANALYSIS_WIDTH`` wide, then the clip is
# decoded again and each frame warped as 16-bit YUV 4:4:4 (no colour conversion, the
# source's depth, range and tags kept) and piped to the intermediate encoder.

#: ``stabilise_clip``'s method tag in the record it returns.
CLIP_STABILISE_METHOD = "opencv"
#: Stage 1 of the camera path: a moving average of 2 * radius + 1 frames (31: about
#: a second of footage) takes out shake.
CLIP_SMOOTH_RADIUS = 15
#: Stage 2: a second moving average over the stage-1 path, 2 * radius + 1 frames (61:
#: about 2 s), takes out speed surges, so a pan the camera operator rushed in spots
#: runs closer to constant speed. A constant-speed pan is its own average, so it is
#: left alone.
CLIP_PACE_RADIUS = 30
#: Every frame is scaled up this much about its centre, so a correction inside the
#: margin never shows an edge (4 %, as benchmarked). It is the floor: a clip whose
#: corrections do not fit raises it (:func:`zoom_for`) up to :data:`CLIP_ZOOM_MAX`,
#: and :func:`clamp_to_margin` corrects only as far as the chosen zoom allows.
CLIP_ZOOM = 1.04
#: The most a clip is ever zoomed (8 %).
CLIP_ZOOM_MAX = 1.08
#: The zoom is raised in these steps, only until this share of frames fits.
CLIP_ZOOM_STEP = 0.005
CLIP_FIT_SHARE = 0.95
#: Motion is tracked at no more than this width; shifts are scaled back up.
CLIP_ANALYSIS_WIDTH = 1280
CLIP_MAX_CORNERS = 400
_CLIP_WARP_PIX_FMT = "yuv444p16le"
_CLIP_STREAM_TIMEOUT_S = 3600


def moving_average(traj, window: int):
    """Centred moving average of each column, edges odd-reflected (so a steady pan
    is its own average, as in :func:`shake_residual`)."""
    import numpy as np

    traj = np.asarray(traj, dtype=np.float64)
    if traj.ndim == 1:
        traj = traj[:, None]
    pad = min(window // 2, len(traj) - 1)
    if pad <= 0:
        return traj.copy()
    padded = np.pad(traj, ((pad, pad), (0, 0)), mode="reflect", reflect_type="odd")
    kernel = np.ones(2 * pad + 1) / (2 * pad + 1)
    return np.stack(
        [np.convolve(padded[:, k], kernel, mode="valid") for k in range(traj.shape[1])], axis=1
    )


def smooth_camera_path(path):
    """The camera path the clip is steered onto: a ~1 s moving average (shake) then a
    ~2 s one over that (pace). ``path`` is ``(n, 3)`` of cumulative dx, dy, roll."""
    stage1 = moving_average(path, 2 * CLIP_SMOOTH_RADIUS + 1)
    return moving_average(stage1, 2 * CLIP_PACE_RADIUS + 1)


def _warp_matrix(dx: float, dy: float, da: float, zoom: float, w: int, h: int):
    """The 3x3 warp ``_warp_encode`` applies: the correction, then the zoom."""
    import math

    import cv2
    import numpy as np

    z = np.vstack([cv2.getRotationMatrix2D((w / 2, h / 2), 0, zoom), [0, 0, 1]])
    m = np.array([[math.cos(da), -math.sin(da), dx], [math.sin(da), math.cos(da), dy], [0, 0, 1]])
    return z @ m


def correction_is_edge_free(correction, w: int, h: int, zoom: float = CLIP_ZOOM) -> bool:
    """True when the frame warped by ``(dx, dy, roll)`` inside ``zoom`` still covers
    the whole output: every output corner samples from inside the source frame."""
    import numpy as np

    dx, dy, da = (float(v) for v in correction)
    inverse = np.linalg.inv(_warp_matrix(dx, dy, da, zoom, w, h))
    corners = np.array([[0, 0, 1], [w, 0, 1], [0, h, 1], [w, h, 1]], dtype=np.float64).T
    src = (inverse @ corners)[:2]
    tol = 1e-6
    return bool(
        (src[0] >= -tol).all() and (src[0] <= w + tol).all()
        and (src[1] >= -tol).all() and (src[1] <= h + tol).all()
    )  # fmt: skip


def zoom_for(corrections, w: int, h: int) -> float:
    """The smallest zoom from :data:`CLIP_ZOOM` up to :data:`CLIP_ZOOM_MAX` (in
    :data:`CLIP_ZOOM_STEP` steps) at which :data:`CLIP_FIT_SHARE` of the frames'
    corrections fit; the cap when none does. A clip that fits at 4 % stays at 4 %."""
    rows = [tuple(r) for r in corrections]
    zoom = CLIP_ZOOM
    while zoom < CLIP_ZOOM_MAX - 1e-9:
        if sum(correction_is_edge_free(r, w, h, zoom) for r in rows) >= CLIP_FIT_SHARE * len(rows):
            return round(zoom, 6)
        zoom += CLIP_ZOOM_STEP
    return CLIP_ZOOM_MAX


def clamp_to_margin(corrections, w: int, h: int, zoom: float = CLIP_ZOOM):
    """Scale each frame's ``(dx, dy, roll)`` down, keeping its direction, until the
    warp stays inside the zoom margin: a surge needing more than the margin is
    corrected as far as fits, never showing an edge."""
    import numpy as np

    out = np.array(corrections, dtype=np.float64, copy=True)
    for k, row in enumerate(out):
        if correction_is_edge_free(row, w, h, zoom):
            continue
        lo, hi = 0.0, 1.0
        for _ in range(30):
            mid = (lo + hi) / 2
            if correction_is_edge_free(row * mid, w, h, zoom):
                lo = mid
            else:
                hi = mid
        out[k] = row * lo
    return out


@dataclass(frozen=True)
class ClipGeometry:
    """The upright frame size a decode yields, and the frame rate to re-time it at."""

    width: int
    height: int
    rate: str


def probe_clip_geometry(path: StrPath, *, run=subprocess.run, ffprobe_bin="ffprobe"):
    """Width and height after the decoder's autorotation, and the average frame rate."""
    argv = [ffprobe_bin, "-v", "error", "-select_streams", "v:0", "-show_entries",
            "stream=width,height,avg_frame_rate,r_frame_rate:stream_tags=rotate:"
            "stream_side_data=rotation", "-of", "json", str(path)]  # fmt: skip
    res = run(argv, capture_output=True, text=True, timeout=_FFMPEG_TIMEOUT_S * 3)
    if res.returncode != 0:
        raise RuntimeError(f"{Path(path).name}: ffprobe failed: {res.stderr.strip()[-300:]}")
    try:
        stream = json.loads(res.stdout)["streams"][0]
        width, height = int(stream["width"]), int(stream["height"])
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"{Path(path).name}: no video stream to stabilise ({exc})") from exc
    turn = [side.get("rotation") for side in stream.get("side_data_list") or []]
    turn.append((stream.get("tags") or {}).get("rotate"))
    if any(t is not None and int(float(t)) % 180 == 90 for t in turn):
        width, height = height, width
    rate = next(
        (r for r in (stream.get("avg_frame_rate"), stream.get("r_frame_rate"))
         if r and not str(r).startswith("0")),
        "30",
    )  # fmt: skip
    return ClipGeometry(width, height, str(rate))


def _frames(argv: list, frame_bytes: int, popen):
    """Each raw frame an ffmpeg decode writes to stdout; raises when it fails."""
    proc = popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        while True:
            raw = proc.stdout.read(frame_bytes)
            if len(raw) < frame_bytes:
                break
            yield raw
        err = proc.stderr.read()
        if proc.wait(timeout=_CLIP_STREAM_TIMEOUT_S) != 0:
            raise RuntimeError(f"decode failed: {err.decode(errors='replace')[-300:]}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def _decode_argv(src: Path, ffmpeg_bin: str, pix_fmt: str, vf: str = "") -> list:
    argv = [ffmpeg_bin, "-nostdin", "-v", "error", "-i", str(src), "-map", "0:v:0"]
    if vf:
        argv += ["-vf", vf]
    return argv + ["-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", pix_fmt, "-"]


def clip_corrections(src: StrPath, geometry: ClipGeometry, *, popen=None, ffmpeg_bin="ffmpeg"):
    """Per-frame ``(dx, dy, roll)`` that moves each frame onto the smoothed camera
    path, in full-size pixels and radians. One row per decoded frame. Not yet clamped
    to the zoom margin: :func:`stabilise_clip` picks the zoom, then clamps."""
    import math

    import cv2
    import numpy as np

    popen = popen or subprocess.Popen
    aw = min(geometry.width, CLIP_ANALYSIS_WIDTH) // 2 * 2
    ah = max(2, round(geometry.height * aw / geometry.width / 2) * 2)
    argv = _decode_argv(Path(src), ffmpeg_bin, "gray", f"scale={aw}:{ah}")
    steps, prev = [], None
    for raw in _frames(argv, aw * ah, popen):
        cur = np.frombuffer(raw, np.uint8).reshape(ah, aw)
        if prev is not None:
            dx = dy = da = 0.0
            pts = cv2.goodFeaturesToTrack(
                prev, maxCorners=CLIP_MAX_CORNERS, qualityLevel=0.01, minDistance=20, blockSize=3
            )
            if pts is not None and len(pts) >= 8:
                nxt, status, _ = cv2.calcOpticalFlowPyrLK(prev, cur, pts, None)
                good = status.ravel() == 1
                if good.sum() >= 8:
                    m, _ = cv2.estimateAffinePartial2D(
                        pts[good], nxt[good], method=cv2.RANSAC, ransacReprojThreshold=3.0
                    )
                    if m is not None:
                        dx, dy, da = m[0, 2], m[1, 2], math.atan2(m[1, 0], m[0, 0])
            steps.append((dx, dy, da))
        prev = cur
    if prev is None:
        raise RuntimeError(f"{Path(src).name}: no frames to stabilise")
    path = np.vstack([np.zeros((1, 3)), np.cumsum(np.asarray(steps).reshape(-1, 3), axis=0)])
    correction = smooth_camera_path(path) - path
    correction[:, :2] *= geometry.width / aw
    return correction


def _warp_encode(
    src, out, geometry, corrections, spec, *, popen, ffmpeg_bin, zoom=CLIP_ZOOM
) -> None:
    """Decode ``src`` again as 16-bit YUV 4:4:4, warp each plane by its frame's
    correction inside ``zoom``, and encode to ``out`` with the source's audio."""
    import math

    import cv2
    import numpy as np

    w, h = geometry.width, geometry.height
    rng = spec.color_range if spec.color_range in ("tv", "pc") else ""
    keep_range = f"scale=in_range={rng}:out_range={rng}" if rng else ""
    decode = _decode_argv(Path(src), ffmpeg_bin, _CLIP_WARP_PIX_FMT, keep_range)
    encode = [ffmpeg_bin, "-nostdin", "-v", "error", "-y", "-f", "rawvideo",
              "-pix_fmt", _CLIP_WARP_PIX_FMT, "-s", f"{w}x{h}", "-r", geometry.rate,
              *_color_flags(spec), "-i", "-", "-i", str(src), "-map", "0:v", "-map", "1:a?",
              *intermediate_video_args(spec), "-c:a", "copy", str(out)]  # fmt: skip
    zoom = np.vstack([cv2.getRotationMatrix2D((w / 2, h / 2), 0, zoom), [0, 0, 1]])
    sink = popen(encode, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        frames = _frames(decode, w * h * 3 * 2, popen)
        try:
            for k, raw in enumerate(frames):
                dx, dy, da = corrections[min(k, len(corrections) - 1)]
                m = np.array(
                    [[math.cos(da), -math.sin(da), dx], [math.sin(da), math.cos(da), dy],
                     [0, 0, 1]]
                )  # fmt: skip
                warp = (zoom @ m)[:2]
                planes = np.frombuffer(raw, np.uint16).reshape(3, h, w)
                for plane in planes:
                    sink.stdin.write(
                        cv2.warpAffine(plane, warp, (w, h), flags=cv2.INTER_LINEAR,
                                       borderMode=cv2.BORDER_REPLICATE).tobytes()
                    )  # fmt: skip
            sink.stdin.close()
        except BrokenPipeError:  # the encoder stopped: its own error says why
            frames.close()
        err = sink.stderr.read()
        if sink.wait(timeout=_CLIP_STREAM_TIMEOUT_S) != 0:
            raise RuntimeError(f"encode failed: {err.decode(errors='replace')[-300:]}")
    finally:
        if sink.poll() is None:
            sink.kill()
            sink.wait()


def stabilise_clip(
    src: StrPath,
    out_dir: StrPath,
    *,
    run: Callable[..., subprocess.CompletedProcess] | None = None,
    popen: Callable[..., subprocess.Popen] | None = None,
    judge: Callable[..., MotionGateResult] | None = None,
    ffmpeg_bin: str = "ffmpeg",
) -> tuple[Path, dict]:
    """Stabilise one clip (OpenCV, see above) and keep it only when
    :func:`judge_stabilisation` says the shake dropped and the borders stayed clean.

    Returns ``(path, record)``: the stabilised file in ``out_dir`` when kept, else
    ``src`` itself, and the record of what was measured and why (``method``,
    ``applied``, ``input_residual``, ``output_residual``, ``input_pace``,
    ``output_pace``, ``trigger`` (which measure called for work), ``zoom``, ``border_coverage``,
    ``reason``). A clip that cannot be read or encoded raises ``RuntimeError`` and
    leaves nothing behind; the day reel's caller turns that into the clip as shot.
    """
    run = run or subprocess.run
    popen = popen or subprocess.Popen
    judge = judge or judge_stabilisation
    src, out_dir = Path(src), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{src.stem}.stabilised.mp4"
    try:
        geometry = probe_clip_geometry(src, run=run)
        corrections = clip_corrections(src, geometry, popen=popen, ffmpeg_bin=ffmpeg_bin)
        zoom = zoom_for(corrections, geometry.width, geometry.height)
        corrections = clamp_to_margin(corrections, geometry.width, geometry.height, zoom)
        spec = probe_stream_spec(src, run=run)
        _warp_encode(
            src, out, geometry, corrections, spec, popen=popen, ffmpeg_bin=ffmpeg_bin, zoom=zoom
        )
        gate = judge(src, out, run=run)
    except Exception as exc:
        out.unlink(missing_ok=True)
        if isinstance(exc, RuntimeError):
            raise
        raise RuntimeError(f"{src.name}: could not be stabilised: {exc}") from exc
    record = {
        "method": CLIP_STABILISE_METHOD,
        "applied": gate.passed,
        "input_residual": round(gate.input_residual, 4),
        "output_residual": round(gate.output_residual, 4),
        "input_pace": round(gate.input_pace, 4),
        "output_pace": round(gate.output_pace, 4),
        "trigger": gate.trigger,
        "zoom": zoom,
        "border_coverage": round(gate.border_coverage, 4),
        "reason": gate.reason,
    }
    if gate.passed:
        return out, record
    out.unlink(missing_ok=True)
    logger.info("stabilised clip not kept for %s: %s", src.name, gate.reason)
    return src, record
