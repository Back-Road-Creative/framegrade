"""Photo reel: N stills -> one vertical MP4, each still moved for what is in it.

Three pure steps, then one render. ``analyse_still`` reads a still once at a
small size and finds where the interest sits (a saliency map weighted toward the
land band under the sky line) and how sharp the land is. ``plan_shots`` turns the
analyses into one move per still -- a drift that travels across the scene and
lands on the subject, a push toward it, a rise from foreground to horizon, or a
pull back to reveal it -- chosen so neighbouring stills never repeat a move and
the reel opens on an entrance and closes on a reveal; each move gets its own
duration from how far it travels. ``plan_motion`` turns one shot into per-frame
crop rectangles. None of them touch ffmpeg or disk, so the taste is testable.

``render_reel`` warps each frame out of the still at sub-pixel precision, so a
slow move glides instead of stepping a pixel at a time, dissolves between stills
while both keep moving, and pipes rgb24 to ffmpeg over stdin.
``assembly.encoder.VideoEncoder`` is not reused: every one of its methods takes
a video *file*, never a raw stream. Each still is the route-story developed
still (``hud._load_still``): one grade for the reel, the still cards and the
inserts. A still that was already graded upstream (a journal day's enhanced photo)
is given as ``pixels`` and read as is (``hud._load_pregraded_still``): never graded
twice. A soft or undersized still is refused at the door, naming it, because a
reel is only as good as its weakest frame.
"""

import logging
import math
import os
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

import cv2
import numpy as np

from ..encoding_constants import (
    LONGFORM_COLOR_PRIMARIES,
    LONGFORM_COLOR_RANGE,
    LONGFORM_COLOR_TRC,
    LONGFORM_COLORSPACE,
    SHORTS_HEIGHT,
    SHORTS_WIDTH,
)
from .develop import PhotoDecodeError

logger = logging.getLogger(__name__)

#: Vertical social format, shared with the shorts encode — one house geometry.
REEL_SIZE = (SHORTS_WIDTH, SHORTS_HEIGHT)
#: Seconds one still holds before its move scales it: long enough to read a
#: landscape through a dissolve at each end, short enough that six stills stay
#: near 20 s. Each move then scales it (a drift by how far it travels, the
#: closing reveal a little longer).
REEL_SECONDS_PER_STILL = 3.5
#: Output cadence. 30 keeps a slow pan smooth; 24 judders on straight lines.
REEL_FPS = 30
#: The dissolve between two stills. Both keep moving through it, so the reel
#: flows instead of stopping dead at every cut. Capped at a quarter of the
#: shortest shot so a short test reel still dissolves.
REEL_CROSSFADE_S = 0.5
#: How far a push travels in (and a pull back out): 20% reads as a deliberate
#: move toward something on a phone; 12% was invisible next to a pan.
REEL_PUSH_ZOOM = 0.20
#: A drift's slight zoom (start, end): keeps a lateral move alive without
#: turning it into a push.
REEL_DRIFT_ZOOM = (0.04, 0.10)
#: A rise holds this zoom so the window has vertical room to climb from the
#: foreground to the horizon.
REEL_RISE_ZOOM = 0.28
#: A drift travels this fraction of the source width (min, max), from the far
#: side of the scene to the subject.
REEL_DRIFT_TRAVEL = (0.18, 0.32)
#: Lateral speed ceiling in window-widths per second. Faster strobes on a
#: phone's 60 Hz panel; slower drags.
REEL_PAN_SPEED = 0.28
#: Each still's share of its base duration, by move: a drift's comes from its
#: travel inside these bounds, a rise lingers a little, a closing pull settles.
REEL_DRIFT_SECONDS = (0.9, 1.4)
REEL_RISE_SECONDS = 1.15
REEL_CLOSE_SECONDS = 1.25
#: Easing: half smoothstep, half linear. Pure smoothstep stops the frame dead at
#: both ends, which a dissolve then shows as a stall.
REEL_EASE = 0.5
#: Land sharpness floor: the 95th percentile of |Laplacian| over the land below
#: the sky line, at REEL_SHARP_WIDTH px, per unit of the land's tonal range.
#: Sharp phone landscapes, overcast included, measured 0.25-0.62; the same
#: photos blurred by 1 px (at that width) measured 0.06-0.11.
REEL_MIN_SHARPNESS = 0.15
REEL_SHARP_WIDTH = 1024
#: The largest upscale a still may need at its widest window. Past this the reel
#: shows mush, so the still is refused rather than stretched.
REEL_MAX_UPSCALE = 1.25
#: Width the saliency map is computed at. Coarse on purpose: a small map finds
#: a headland or a village, not a fence post.
REEL_ANALYSIS_WIDTH = 160
#: A held still shows banding a moving frame hides, so quality over size; the
#: content is near-static, which makes ``slow`` cheap.
REEL_CRF = 18
REEL_PRESET = "slow"
REEL_TIMEOUT_S = 900
#: The one colour conversion in this module. Frames arrive as **true full-range**
#: rgb24 (``develop.decode`` hands back 0-255 RGB), and the encode is 4:2:0 YUV, so
#: something must decide where 0 and 255 land. Leaving it to swscale's defaults made
#: a shipped artefact's range convention implicit — the class of bug the rest of the
#: pipeline stamps its way out of. State it: full-range in, limited-range BT.709 out,
#: which is what the ``-color_*`` flags below then declare. ``format=yuv420p``
#: downstream is what makes ``scale`` negotiate YUV as its output, so the range and
#: matrix options apply to a real RGB->YUV hop rather than an RGB->RGB no-op. The
#: trailing ``setparams`` is not decoration: filtered-frame properties beat the
#: ``-color_*`` output options at the encoder, so without it primaries and transfer
#: ship ``unknown`` no matter what the command line says (measured, not assumed).
REEL_RANGE_FILTER = (
    f"scale=in_range=full:out_range={LONGFORM_COLOR_RANGE}"
    f":out_color_matrix={LONGFORM_COLORSPACE},format=yuv420p"
    f",setparams=range={LONGFORM_COLOR_RANGE}:colorspace={LONGFORM_COLORSPACE}"
    f":color_primaries={LONGFORM_COLOR_PRIMARIES}:color_trc={LONGFORM_COLOR_TRC}"
)


def _load_still(path: Path, pregraded: bool = False):
    """``route_story.hud._load_still`` (or, for a still graded upstream,
    ``hud._load_pregraded_still``), imported late (hud imports this package)."""
    from ..route_story import hud

    return hud._load_pregraded_still(path) if pregraded else hud._load_still(path)


class ReelError(RuntimeError):
    """A reel could not be rendered. Always names the offending input."""


class CropRect(NamedTuple):
    """One frame's source-pixel crop window, in float pixels."""

    x: float
    y: float
    width: float
    height: float


class Window(NamedTuple):
    """Where the camera looks: centre as a fraction of the source, and zoom
    (1.0 = the largest output-aspect window the source holds)."""

    cx: float
    cy: float
    zoom: float


class Shot(NamedTuple):
    """One still's move: ``push``, ``pull``, ``drift`` or ``rise``."""

    move: str
    start: Window
    end: Window
    duration: float


class StillAnalysis(NamedTuple):
    """What ``plan_shots`` needs to know about a still. Fractions of the source."""

    width: int
    height: int
    subject_x: float
    subject_y: float
    sky_line: float  # 0.0 = no sky; else the row where land begins
    sharpness: float


MOVES = ("drift", "push", "rise", "pull")


def _spectral_residual(channel: np.ndarray) -> np.ndarray:
    """Hou & Zhang's spectral-residual saliency of one channel."""
    spectrum = np.fft.fft2(channel)
    log_amp = np.log(np.abs(spectrum) + 1e-9)
    residual = log_amp - cv2.blur(log_amp, (3, 3))
    sal = np.abs(np.fft.ifft2(np.exp(residual + 1j * np.angle(spectrum)))) ** 2
    return cv2.GaussianBlur(sal, (0, 0), 2.5)


def analyse_still(rgb: np.ndarray) -> StillAnalysis:
    """Find the subject, the sky line and the land's sharpness. Pure, deterministic.

    Saliency is spectral residual at two coarse scales plus global colour
    contrast (white water, a painted sheep, green against brown), weighted toward
    the land band under the sky line and away from the frame edges, where no
    9:16 window can centre anyway. The subject is the peak of that map after a
    wide blur, so it lands on a region (a village, a headland) rather than a
    speck.
    """
    src_h, src_w = rgb.shape[:2]
    w = REEL_ANALYSIS_WIDTH
    h = max(8, round(src_h * w / src_w))
    small = cv2.resize(np.ascontiguousarray(rgb[..., :3]), (w, h), interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(small, cv2.COLOR_RGB2LAB).astype(np.float64)

    gray = lab[..., 0]
    grad = np.hypot(cv2.Sobel(gray, cv2.CV_64F, 1, 0), cv2.Sobel(gray, cv2.CV_64F, 0, 1))
    rows = cv2.GaussianBlur(grad.mean(axis=1).reshape(-1, 1), (0, 0), 2).ravel()
    # Sky is the smooth band at the top: rows calmer than 40% of the lower
    # half's typical detail. Never more than 70% of the frame.
    calm = 0.4 * float(np.median(rows[h // 2 :]))
    sky = 0
    while sky < int(0.7 * h) and rows[sky] < calm:
        sky += 1
    if sky < 0.08 * h:
        sky = 0

    sal = np.zeros((h, w))
    for ws in (48, 96):
        hs = max(4, round(h * ws / w))
        coarse = cv2.resize(lab, (ws, hs), interpolation=cv2.INTER_AREA)
        level = sum(_spectral_residual(coarse[..., c]) for c in range(3))
        sal += cv2.resize(level / max(level.max(), 1e-12), (w, h), interpolation=cv2.INTER_LINEAR)
    blurred = cv2.GaussianBlur(lab, (0, 0), w * 0.01 + 1)
    contrast = np.sqrt(((blurred - lab.reshape(-1, 3).mean(axis=0)) ** 2).sum(axis=2))
    sal = sal / 2 + contrast / max(contrast.max(), 1e-12)

    ys = np.arange(h) / h
    xs = np.arange(w) / w
    if sky:
        band = sky / h + 0.18
        prior_y = 0.35 + 0.65 * np.exp(-0.5 * ((ys - band) / 0.22) ** 2)
        prior_y[:sky] *= 0.1
    else:
        prior_y = np.ones(h)
    taper_x = np.clip(np.minimum(xs, 1 - xs) / 0.12, 0, 1)
    taper_y = np.clip(np.minimum(ys, 1 - ys) / 0.08, 0, 1)
    density = cv2.GaussianBlur(sal * np.outer(prior_y * taper_y, taper_x), (0, 0), w * 0.06)
    peak_y, peak_x = np.unravel_index(int(np.argmax(density)), density.shape)

    return StillAnalysis(
        src_w, src_h, (peak_x + 0.5) / w, (peak_y + 0.5) / h, sky / h, _sharpness(rgb, sky / h)
    )


def _sharpness(rgb: np.ndarray, sky_line: float) -> float:
    """95th-percentile |Laplacian| of the land, per unit of its tonal range.

    Measured at a fixed width so the number means the same for every camera,
    and only below the sky line, because an overcast sky is smooth in a sharp
    photo too. Dividing by the land's 5-95% range keeps a sharp, flat-lit
    overcast scene from reading as soft.
    """
    src_h, src_w = rgb.shape[:2]
    w = min(REEL_SHARP_WIDTH, src_w)
    h = max(8, round(src_h * w / src_w))
    gray = cv2.cvtColor(
        cv2.resize(np.ascontiguousarray(rgb[..., :3]), (w, h), interpolation=cv2.INTER_AREA),
        cv2.COLOR_RGB2GRAY,
    ).astype(np.float64)
    land = gray[int(sky_line * h) :] if sky_line < 0.9 else gray
    lap = np.abs(cv2.Laplacian(land, cv2.CV_64F))[1:-1, 1:-1]
    lo, hi = np.percentile(land, (5, 95))
    if lap.size == 0 or hi - lo < 1.0:
        return 0.0
    return float(np.percentile(lap, 95) / (hi - lo))


def _window_fraction(source_size, output_size) -> tuple[float, float]:
    """Width and height of the zoom-1.0 window as fractions of the source."""
    src_w, src_h = source_size
    aspect = output_size[0] / output_size[1]
    base = min(float(src_h), src_w / aspect)
    return base * aspect / src_w, base / src_h


def _max_zoom(source_size, output_size) -> float:
    """The tightest zoom the source can show without upscaling (never below 1)."""
    src_w, src_h = source_size
    aspect = output_size[0] / output_size[1]
    base = min(float(src_h), src_w / aspect)
    return max(1.0, base / output_size[1])


def _fit(cx: float, cy: float, zoom: float, fractions) -> Window:
    """``Window`` with its centre moved just far enough to sit inside the source."""
    hw, hh = fractions[0] / (2 * zoom), fractions[1] / (2 * zoom)
    return Window(min(max(cx, hw), 1 - hw), min(max(cy, hh), 1 - hh), zoom)


def _candidates(a: StillAnalysis, output_size, seconds: float) -> dict[str, Shot]:
    """Every move this still can carry, each already fitted inside the source."""
    frac = _window_fraction((a.width, a.height), output_size)
    top = _max_zoom((a.width, a.height), output_size)
    sx, sy = a.subject_x, a.subject_y
    shots = {}

    push_zoom = min(1.0 + REEL_PUSH_ZOOM, top)
    if push_zoom > 1.03:
        wide = _fit(sx + (0.5 - sx) * 0.3, 0.5, 1.0, frac)
        tight = _fit(sx, sy, push_zoom, frac)
        shots["push"] = Shot("push", wide, tight, seconds)
        shots["pull"] = Shot("pull", tight, wide, seconds)

    slack_x = 1.0 - frac[0]
    if slack_x >= 0.15:
        z0, z1 = (min(1.0 + z, top) for z in REEL_DRIFT_ZOOM)
        end = _fit(sx, min(max(sy, 0.5 - 0.05), 0.5 + 0.05), z1, frac)
        room_left, room_right = end.cx - frac[0] / (2 * z0), 1 - frac[0] / (2 * z0) - end.cx
        # Come in from the side with more scene, so the drift shows the most.
        sign = -1.0 if room_left >= room_right else 1.0
        travel = min(max(REEL_DRIFT_TRAVEL[0], max(room_left, room_right)), REEL_DRIFT_TRAVEL[1])
        start = _fit(end.cx + sign * travel, end.cy, z0, frac)
        widths = abs(end.cx - start.cx) / (frac[0] / z0)
        if widths > 0.15:
            lo, hi = REEL_DRIFT_SECONDS
            duration = min(max(widths / REEL_PAN_SPEED, lo * seconds), hi * seconds)
            shots["drift"] = Shot("drift", start, end, duration)

    rise_zoom = min(1.0 + REEL_RISE_ZOOM, top)
    if a.sky_line and 0.12 <= a.sky_line <= 0.55 and rise_zoom > 1.15:
        low = _fit(sx, 1.0, rise_zoom, frac)
        high = _fit(sx, a.sky_line + 0.12, rise_zoom, frac)
        if low.cy - high.cy > 0.06:
            shots["rise"] = Shot("rise", low, high, seconds * REEL_RISE_SECONDS)
    return shots


def plan_shots(
    analyses, output_size=REEL_SIZE, seconds=REEL_SECONDS_PER_STILL, focus=None
) -> list[Shot]:
    """One move per still, chosen for the still and for its neighbours. Pure.

    Each still scores every move it can carry: a drift suits a subject off to
    one side (there is scene to travel across), a rise suits land under a clear
    sky line. Then the sequence: no move twice running, a drift never reverses
    the one before it (the left-right ping-pong that made the old reel drone),
    the first still enters (rise, drift or push) and the last one pulls back to
    reveal. ``focus`` maps a still's index to an (x, y) subject that overrides
    the analysis, for the eye that knows the tower is the point of the shot.
    """
    focus = focus or {}
    shots: list[Shot] = []
    last = len(analyses) - 1
    for i, a in enumerate(analyses):
        if i in focus:
            fx, fy = focus[i]
            a = a._replace(subject_x=float(fx), subject_y=float(fy))
        options = _candidates(a, output_size, seconds)
        if not options:
            whole = Window(0.5, 0.5, 1.0)
            shots.append(Shot("hold", whole, whole, seconds))
            continue
        prev = shots[-1] if shots else None
        before = shots[-2] if len(shots) > 1 else None

        def score(move: str) -> float:
            value = {"drift": 1.0, "push": 0.9, "rise": 0.95, "pull": 0.6}[move]
            if move == "drift":
                value += 0.8 * abs(a.subject_x - 0.5)
            if i == 0:
                value += {"rise": 0.3, "push": 0.2, "drift": 0.2, "pull": -0.6}[move]
            if i == last and last > 0:
                value += 0.9 if move == "pull" else 0.0
            if prev and prev.move == move:
                value -= 1.0
            if before and before.move == move:
                value -= 0.4
            if move == "drift" and prev and prev.move == "drift":
                prev_dir = prev.end.cx - prev.start.cx
                this_dir = options["drift"].end.cx - options["drift"].start.cx
                if prev_dir * this_dir < 0:
                    value -= 0.3
            return value

        move = max(options, key=lambda m: (score(m), -MOVES.index(m)))
        shot = options[move]
        if i == last and last > 0:
            shot = shot._replace(duration=max(shot.duration, seconds * REEL_CLOSE_SECONDS))
        shots.append(shot)
    return shots


def _ease(t: float) -> float:
    return t + REEL_EASE * (t * t * (3.0 - 2.0 * t) - t)


def plan_motion(source_size, shot: Shot, output_size=REEL_SIZE, fps=REEL_FPS) -> list[CropRect]:
    """Per-frame crop rectangles for one shot. Pure: no I/O, no encoder.

    Every rect carries the output aspect exactly (width is ``height * aspect``)
    and sits inside the source: the base window is stepped down until it fits,
    and each offset is clamped into the slack the zoom opens.
    """
    src_w, src_h = source_size
    aspect = output_size[0] / output_size[1]
    # ``src_w / aspect * aspect`` can land a hair over src_w in binary floating
    # point, so step it down until it cannot.
    base = min(float(src_h), src_w / aspect)
    while base * aspect > src_w:
        base = math.nextafter(base, 0.0)
    frames = max(2, round(shot.duration * fps))
    rects = []
    for i in range(frames):
        e = _ease(i / (frames - 1))
        zoom = shot.start.zoom + (shot.end.zoom - shot.start.zoom) * e
        cx = shot.start.cx + (shot.end.cx - shot.start.cx) * e
        cy = shot.start.cy + (shot.end.cy - shot.start.cy) * e
        height = base / zoom
        width = height * aspect
        x = min(max(cx * src_w - width / 2, 0.0), src_w - width)
        y = min(max(cy * src_h - height / 2, 0.0), src_h - height)
        rects.append(CropRect(x, y, width, height))
    return rects


def crossfade_frames(shots, fps=REEL_FPS) -> int:
    """Frames each dissolve lasts: REEL_CROSSFADE_S, at most a quarter of the
    shortest shot, none for a single still."""
    if len(shots) < 2:
        return 0
    shortest = min(max(2, round(s.duration * fps)) for s in shots)
    return min(round(REEL_CROSSFADE_S * fps), shortest // 4)


def reel_frame_count(shots, fps=REEL_FPS) -> int:
    """Total frames ``render_reel`` writes for ``shots``."""
    total = sum(max(2, round(s.duration * fps)) for s in shots)
    return total - crossfade_frames(shots, fps) * (len(shots) - 1)


def _frame(rgb: np.ndarray, rect: CropRect, size: tuple[int, int]) -> np.ndarray:
    """Resample ``rect`` out of ``rgb`` to ``size`` at sub-pixel precision, so a
    slow move glides rather than stepping one whole pixel at a time."""
    scale = size[0] / rect.width
    matrix = np.array([[scale, 0.0, -rect.x * scale], [0.0, scale, -rect.y * scale]])
    return cv2.warpAffine(
        rgb, matrix, size, flags=cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_REFLECT
    )


def _working_copy(rgb: np.ndarray, shot: Shot, size: tuple[int, int]) -> np.ndarray:
    """The still scaled down (area-averaged) to the most the shot can use: its
    tightest window at 1:1. Keeps a 50 MP still from costing 50 MP a frame, and
    keeps the per-frame resample near 1:1, where Lanczos does not alias."""
    src_h, src_w = rgb.shape[:2]
    aspect = size[0] / size[1]
    base = min(float(src_h), src_w / aspect)
    tight = base / max(shot.start.zoom, shot.end.zoom)
    factor = size[1] / tight
    if factor >= 1.0:
        return rgb
    dims = (max(1, round(src_w * factor)), max(1, round(src_h * factor)))
    return cv2.resize(rgb, dims, interpolation=cv2.INTER_AREA)


def _quality_problems(path: Path, a: StillAnalysis, size) -> list[str]:
    problems = []
    if a.sharpness < REEL_MIN_SHARPNESS:
        problems.append(f"{path.name} is soft (sharpness {a.sharpness:.2f} < {REEL_MIN_SHARPNESS})")
    aspect = size[0] / size[1]
    base = min(float(a.height), a.width / aspect)
    if size[1] / base > REEL_MAX_UPSCALE:
        problems.append(
            f"{path.name} is too small ({a.width}x{a.height} would be upscaled "
            f"{size[1] / base:.1f}x)"
        )
    return problems


def _check_stills(paths) -> list[Path]:
    stills = [Path(p) for p in paths]
    if not stills:
        raise ReelError("no stills given: a reel needs at least one photo")
    if missing := [str(p) for p in stills if not p.is_file()]:
        raise ReelError(f"unreadable still(s): {', '.join(missing)}")
    return stills


def _check_output(output) -> Path:
    out = Path(output).expanduser()
    if not (out.parent.is_dir() and os.access(out.parent, os.W_OK)):
        raise ReelError(f"cannot write {out}: {out.parent} is not a writable directory")
    return out


def _check(paths, output) -> tuple[list[Path], Path]:
    """Upstream gate: refuse at the door, before a byte is decoded or encoded."""
    return _check_stills(paths), _check_output(output)


@contextmanager
def _one_thread():
    """cv2's thread pool is not deterministic across runs; pin it for the whole
    plan and render, exactly as the Mertens fuse does."""
    pool = cv2.getNumThreads()
    cv2.setNumThreads(1)
    try:
        yield
    finally:
        cv2.setNumThreads(pool)


def build_encode_cmd(out: Path, fps: int, size: tuple[int, int]) -> list[str]:
    """The ffmpeg invocation ``render_reel`` pipes frames into. Pure, so the colour
    contract (explicit RGB->YUV range + the tags that describe it) is unit-testable
    without a render — the same split that keeps ``plan_motion`` testable."""
    return [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pixel_format", "rgb24",
        "-video_size", f"{size[0]}x{size[1]}", "-framerate", str(fps), "-i", "-",
        "-an", "-vf", REEL_RANGE_FILTER,
        "-c:v", "libx264", "-preset", REEL_PRESET, "-crf", str(REEL_CRF),
        "-pix_fmt", "yuv420p",
        "-color_range", LONGFORM_COLOR_RANGE, "-colorspace", LONGFORM_COLORSPACE,
        "-color_primaries", LONGFORM_COLOR_PRIMARIES, "-color_trc", LONGFORM_COLOR_TRC,
        "-movflags", "+faststart", str(out),
    ]  # fmt: skip


def _plan(stills, seconds, size, focus, allow_low_quality, pixels=None) -> list:
    """``[(path, analysis, shot), ...]``: the analysis and planning half of a render,
    with threads already pinned by the caller. With ``pixels`` (one pre-graded file
    per still) each still is analysed on its pre-graded file; ``path`` stays the
    still's own, so every message names it."""
    analyses = []
    for index, path in enumerate(stills):
        source = pixels[index] if pixels else path
        try:
            analyses.append(analyse_still(np.asarray(_load_still(source, bool(pixels)))))
        except (OSError, PhotoDecodeError, ValueError) as exc:
            raise ReelError(f"cannot read {source}: {exc}") from exc
    if not allow_low_quality:
        problems = [
            p for path, a in zip(stills, analyses) for p in _quality_problems(path, a, size)
        ]
        if problems:
            raise ReelError("refusing low-quality still(s): " + "; ".join(problems))
    # A reviewer's focus replaces the analysed subject before planning, so
    # the plan the log and ``on_plan`` show is the plan that renders.
    for index, (fx, fy) in (focus or {}).items():
        analyses[index] = analyses[index]._replace(subject_x=float(fx), subject_y=float(fy))
    shots = plan_shots(analyses, size, seconds)
    for index, (path, a, shot) in enumerate(zip(stills, analyses, shots)):
        logger.info(
            "Reel still %d/%d %s: %s %.1fs, subject (%.2f, %.2f), sharpness %.2f",
            index + 1, len(stills), path.name, shot.move, shot.duration,
            a.subject_x, a.subject_y, a.sharpness,
        )  # fmt: skip
    return list(zip(stills, analyses, shots))


def plan_reel(
    paths,
    seconds=REEL_SECONDS_PER_STILL,
    size=REEL_SIZE,
    *,
    focus=None,
    allow_low_quality=False,
    pixels=None,
) -> list:
    """Analyse and plan ``paths`` without rendering: ``[(path, analysis, shot), ...]``,
    exactly what :func:`render_reel` would render (``reel_plan`` saves it before the
    day's Approve). Refuses what ``render_reel`` refuses, naming the still. ``pixels``
    (one per still, in order) are the stills' pre-graded files, used as is."""
    stills = _check_stills(paths)
    if pixels is not None:
        pixels = _check_stills(pixels)
        if len(pixels) != len(stills):
            raise ReelError(f"{len(stills)} still(s) but {len(pixels)} pre-graded file(s)")
    with _one_thread():
        return _plan(stills, seconds, size, focus, allow_low_quality, pixels)


def render_reel(
    paths,
    output,
    seconds=REEL_SECONDS_PER_STILL,
    fps=REEL_FPS,
    size=REEL_SIZE,
    *,
    focus=None,
    allow_low_quality=False,
    on_plan=None,
) -> Path:
    """Render ``paths`` as one vertical reel and return the output.

    Two passes so no more than two stills are ever in memory: the first analyses
    each still and plans every shot (the sequence needs all of them), the second
    renders, holding the outgoing still only through its dissolve. ``on_plan``
    is called once with ``[(path, analysis, shot), ...]`` before encoding.
    """
    stills, out = _check(paths, output)
    with _one_thread():
        rows = _plan(stills, seconds, size, focus, allow_low_quality)
        if on_plan is not None:
            on_plan(list(rows))
        _encode(stills, [shot for _p, _a, shot in rows], out, fps, size)
    return out


def developed_still(
    path: Path, shot: Shot, size=REEL_SIZE, *, pregraded: bool = False
) -> np.ndarray:
    """The exact rgb24 pixels ``render_reel`` moves over for ``shot``: the developed
    still (``hud._load_still``; with ``pregraded``, ``path`` already graded upstream and
    read as is), area-averaged down to what the shot's tightest window uses at 1:1.
    Saved losslessly, it renders the same frames with no original and no grade
    (``render_shots(..., developed=True)``)."""
    rgb = np.asarray(_load_still(path, pregraded))
    return _working_copy(np.ascontiguousarray(rgb[..., :3]), shot, size)


def _load_developed(path: Path) -> np.ndarray:
    """A still :func:`developed_still` saved: read as is (no grade, no rescale)."""
    bgr = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if bgr is None:
        raise ReelError(f"cannot read developed still {path}")
    return np.ascontiguousarray(bgr[..., ::-1])


def render_shots(
    paths, shots, output, fps=REEL_FPS, size=REEL_SIZE, *, developed: bool = False
) -> Path:
    """Render ``paths`` with ``shots`` exactly as given: no analysis, no planning.
    The one way a saved plan becomes a video (``reel_plan.render_from_plan``). With
    ``developed`` each path is a still :func:`developed_still` saved, used as is."""
    stills, out = _check(paths, output)
    shots = list(shots)
    if len(shots) != len(stills):
        raise ReelError(f"{len(stills)} still(s) but {len(shots)} shot(s): the plan does not fit")
    with _one_thread():
        _encode(stills, shots, out, fps, size, developed=developed)
    return out


def _shot_frames(path: Path, shot: Shot, fps: int, size, developed: bool = False):
    rgb = _load_developed(path) if developed else developed_still(path, shot, size)
    for rect in plan_motion((rgb.shape[1], rgb.shape[0]), shot, size, fps):
        yield _frame(rgb, rect, size)


def _encode(stills, shots, out: Path, fps: int, size, developed: bool = False) -> None:
    cmd = build_encode_cmd(out, fps, size)
    fade = crossfade_frames(shots, fps)
    with tempfile.TemporaryFile() as errfile:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=errfile)
        try:
            pending: list[np.ndarray] = []  # the outgoing still's last frames
            for index, (path, shot) in enumerate(zip(stills, shots)):
                count = max(2, round(shot.duration * fps))
                closing = index == len(stills) - 1
                held: list[np.ndarray] = []
                for k, frame in enumerate(_shot_frames(path, shot, fps, size, developed)):
                    if k < len(pending):
                        # Dissolve: the outgoing still's last frames under this
                        # one's first, both still moving.
                        alpha = (k + 1) / (len(pending) + 1)
                        mixed = pending[k].astype(np.float32) * (1 - alpha) + frame * alpha
                        frame = np.clip(mixed + 0.5, 0, 255).astype(np.uint8)
                    if not closing and k >= count - fade:
                        held.append(frame)
                    else:
                        proc.stdin.write(frame.tobytes())
                pending = held
            proc.stdin.close()
            code, why = proc.wait(timeout=REEL_TIMEOUT_S), ""
        except (OSError, PhotoDecodeError, ValueError, ReelError, subprocess.TimeoutExpired) as exc:
            proc.kill()
            code, why = -1, f"{exc}: "
        if code != 0 or not out.is_file():
            errfile.seek(0)
            tail_text = errfile.read().decode(errors="replace").strip()[-400:]
            raise ReelError(f"reel render failed for {out}: {why}ffmpeg exit {code}: {tail_text}")
