"""The measured grade for one short clip (a day reel's phone video).

The same grade engine the day master uses, in its video mode: frames sampled across
the clip (``color_analysis.sample_frames``, in the clip's probed range), each
measured (``analyze_frame``), aggregated into one set of stats, turned into one
correction (``compute_correction(mode=GRADE_MODE_VIDEO)``) and baked into a 3D LUT
(``params_to_lut3d_cube``) with the measured denoise/sharpen after it
(``build_filter_chain``), run at the 16-bit working format, then squeezed to
limited range as the day master is. One uniform grade per clip: a phone clip is
seconds long, not a day.

An HDR clip (PQ or HLG transfer, or BT.2020 primaries) is not graded: the grade is
measured and baked for SDR BT.709, so it is returned unchanged and the record says
why. A measured identity grade is not encoded either. Anything that fails raises,
naming the clip.
"""

from __future__ import annotations

import json
import logging
import subprocess
import tempfile
from dataclasses import asdict, replace
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

CLIP_GRADE_METHOD = "measured grade (video mode, LUT)"
#: Frames sampled from a clip: enough to meter a scene that changes, few enough to
#: stay a second or two of decode. Never sampled closer than this many seconds apart.
CLIP_GRADE_SAMPLES = 12
CLIP_GRADE_MIN_INTERVAL_S = 0.5
_HDR_TRANSFERS = frozenset({"smpte2084", "arib-std-b67"})
_WIDE_PRIMARIES = frozenset({"bt2020"})
_TIMEOUT_S = 600


class ClipGradeError(RuntimeError):
    """A clip could not be graded. Always names the clip."""


def _probe(src: Path, run) -> dict:
    argv = [
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-of", "json",
        "-show_entries",
        "stream=width,height,pix_fmt,color_range,color_space,color_primaries,color_transfer"
        ":format=duration",
        str(src),
    ]  # fmt: skip
    res = run(argv, capture_output=True, text=True, timeout=60)
    try:
        doc = json.loads(res.stdout)
        stream = doc["streams"][0]
        duration = float(doc.get("format", {}).get("duration") or 0)
    except (ValueError, KeyError, IndexError, TypeError):
        raise ClipGradeError(f"{src.name}: could not probe the clip: {res.stderr[-300:]}") from None
    return {**stream, "duration": duration}


def grade_clip(
    src,
    out_dir,
    *,
    run: Callable[..., subprocess.CompletedProcess] | None = None,
    sample: Callable | None = None,
) -> tuple[Path, dict]:
    """Grade ``src`` into ``out_dir``. Returns ``(path, record)``: the graded file,
    or ``src`` unchanged when the grade is not applied (HDR, identity), and the
    record (``applied``, ``reason``, the correction it measured)."""
    from .color_analysis import (
        aggregate_segment_stats,
        analyze_frame,
        sample_frames,
        scale_range_token,
    )
    from .color_correction import GRADE_MODE_VIDEO, compute_correction, params_to_lut3d_cube
    from .color_filters import build_filter_chain
    from .stabilize import intermediate_video_args, probe_stream_spec

    run = run or subprocess.run
    sample = sample or sample_frames
    src, out_dir = Path(src), Path(out_dir)
    info = _probe(src, run)
    record: dict = {"method": CLIP_GRADE_METHOD, "applied": False, "reason": ""}
    transfer = str(info.get("color_transfer") or "").lower()
    primaries = str(info.get("color_primaries") or "").lower()
    if transfer in _HDR_TRANSFERS or primaries in _WIDE_PRIMARIES:
        record["reason"] = (
            f"HDR clip (transfer {transfer or 'unknown'}, primaries {primaries or 'unknown'}): "
            "the measured grade is for SDR BT.709, so the clip is not graded"
        )
        logger.warning("%s: %s", src.name, record["reason"])
        return src, record
    duration = float(info.get("duration") or 0)
    if duration <= 0:
        raise ClipGradeError(f"{src.name}: the clip has no duration to sample")
    source_range = scale_range_token(str(info.get("color_range") or ""))
    interval = max(CLIP_GRADE_MIN_INTERVAL_S, duration / CLIP_GRADE_SAMPLES)
    frames = sample(src, duration, interval=interval, source_range=source_range)
    if not frames:
        raise ClipGradeError(f"{src.name}: no frames could be sampled to measure the grade")
    stats = aggregate_segment_stats([analyze_frame(f) for f in frames])
    params = compute_correction(
        stats, mode=GRADE_MODE_VIDEO, frame_width=int(info.get("width") or 1920)
    )
    record.update(frames=len(frames), source_range=source_range, params=asdict(params))
    if build_filter_chain([params]) == "null":
        record["reason"] = "the measured grade is an identity: nothing to correct"
        return src, record

    from .single_pass import GRADE_WORKING_FORMAT

    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{src.stem}.graded.mp4"
    with tempfile.TemporaryDirectory(prefix="clip-grade-", dir=out_dir) as tmp:
        lut = params_to_lut3d_cube(params, output_path=Path(tmp) / "grade.cube")
        vf = ",".join(
            [
                f"setrange={source_range}",
                f"format={GRADE_WORKING_FORMAT}",
                build_filter_chain([params], lut_paths=[lut]),
                f"scale=in_range={source_range}:out_range=limited",
            ]
        )
        # The graded pixels are limited range whatever the source was: tag them so.
        spec = replace(probe_stream_spec(src, run=run), color_range="tv")
        argv = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", vf]
        argv += [*intermediate_video_args(spec), "-c:a", "copy", str(out)]
        res = run(argv, capture_output=True, text=True, timeout=_TIMEOUT_S)
    if res.returncode != 0 or not out.is_file():
        out.unlink(missing_ok=True)
        raise ClipGradeError(f"{src.name}: grade encode failed (rc={res.returncode}): "
                             f"{(res.stderr or '')[-800:]}")  # fmt: skip
    record.update(applied=True, reason="")
    return out, record
