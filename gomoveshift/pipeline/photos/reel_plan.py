"""The photo reel's saved plan: every judgement made once, before the day's Approve.

``journal-day`` analyses the reel's stills and plans their moves
(:func:`reel.plan_reel`) and writes the result as ``reel-plan.json`` into the
day's artifacts, beside the developed stills it keeps (``reel-stills/NN.png``:
the exact pixels each move uses, so the originals can be deleted after the run):
each kept still's file name and sha256 (and its original's), its order, the focus point the
move lands on (the analysis's, or the owner's ``--reel-focus``), its motion (the
move chosen for that still from what is in it, with its start and end windows) and
its seconds, plus the fps, the frame size and the quote. After the Approve,
``day-reels`` renders the reel from that file alone (:func:`render_from_plan`): it
never analyses or plans again, so the reel that posts is the reel that was
reviewed. A missing plan, a plan that fails validation, or a still whose sha256
no longer matches is refused naming the problem (:class:`ReelPlanError`); nothing
is re-planned in its place.

Floats are written with ``json``'s shortest round-trip repr, so a loaded plan's
windows and seconds equal the planned ones bit for bit.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
from pathlib import Path

import cv2
import numpy as np

from .reel import (
    MOVES,
    REEL_FPS,
    REEL_SECONDS_PER_STILL,
    REEL_SIZE,
    ReelError,
    Shot,
    Window,
    developed_still,
    plan_reel,
    reel_frame_count,
    render_shots,
)

PLAN_NAME = "reel-plan.json"
PLAN_SCHEMA = "gms.reel_plan/v1"
#: ``plan_shots`` holds a still that can carry no move.
PLAN_MOVES = (*MOVES, "hold")
#: The plan's stills are the developed pixels each move uses, kept beside the plan.
STILLS_KIND = "developed"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_QUOTE_CHARS = 200
_PROBE_TIMEOUT_S = 60


class ReelPlanError(ReelError):
    """The plan is missing, malformed, or does not match its stills. Always names
    what is wrong; the reel is never re-planned to get past it."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _window(w: Window) -> dict:
    return {"cx": w.cx, "cy": w.cy, "zoom": w.zoom}


def make_plan(
    stills,
    keep_dir: Path,
    *,
    seconds: float = REEL_SECONDS_PER_STILL,
    fps: int = REEL_FPS,
    size=REEL_SIZE,
    focus=None,
    quote: str = "",
    gps=None,
    order_rule: str = "as given",
    allow_low_quality: bool = False,
    pixels=None,
) -> dict:
    """Plan ``stills`` (in reel order), keep each developed still in ``keep_dir``,
    and return the plan document.

    Each still is analysed and planned once (:func:`reel.plan_reel`), then saved as
    the exact pixels its move uses (:func:`reel.developed_still`, lossless PNG, no
    metadata) as ``keep_dir/NN.png``. The plan names those kept files and their
    sha256, so the originals can be deleted after the run; each entry also records
    the original's file name and sha256 (``source``). ``focus`` maps a 0-based still
    index to the owner's ``(x, y)``. ``gps`` maps an original's file name to its GPS
    record (``{"lat", "lon", "source", "read_at"}``) or None, carried so the reel's
    place line knows how sure each still's position is. Raises ``ReelError``
    (naming the still) for a still ``render_reel`` would refuse. ``pixels`` (one per
    still, in order) are the stills' files as already graded upstream (a journal day's
    enhanced photos): planned and kept from those, never graded again; ``source`` still
    records the original."""
    focus = dict(focus or {})
    gps = dict(gps or {})
    rows = plan_reel(
        stills, seconds, size, focus=focus, allow_low_quality=allow_low_quality, pixels=pixels
    )
    graded = list(pixels) if pixels is not None else None
    keep_dir = Path(keep_dir)
    keep_dir.mkdir(parents=True, exist_ok=True)
    for old in keep_dir.glob("*.png"):
        old.unlink()
    entries = []
    for index, (path, analysis, shot) in enumerate(rows):
        kept = keep_dir / f"{index + 1:02d}.png"
        if graded is None:
            rgb = developed_still(path, shot, size)
        else:
            rgb = developed_still(graded[index], shot, size, pregraded=True)
        if not cv2.imwrite(str(kept), np.ascontiguousarray(rgb[..., ::-1])):
            raise ReelPlanError(f"could not keep the developed still {kept}")
        entries.append(
            {
                "order": index + 1,
                "file": kept.name,
                "sha256": sha256_file(kept),
                "source": {"file": Path(path).name, "sha256": sha256_file(path)},
                "focus": {
                    "x": analysis.subject_x,
                    "y": analysis.subject_y,
                    "from": "owner" if index in focus else "analysis",
                },
                "motion": {
                    "move": shot.move,
                    "start": _window(shot.start),
                    "end": _window(shot.end),
                },
                "seconds": shot.duration,
                "analysis": {
                    "width": analysis.width,
                    "height": analysis.height,
                    "sky_line": analysis.sky_line,
                    "sharpness": analysis.sharpness,
                },
                "gps": gps.get(Path(path).name),
            }
        )
    shots = [shot for _p, _a, shot in rows]
    return {
        "schema": PLAN_SCHEMA,
        "stills_kind": STILLS_KIND,
        "order_rule": order_rule,
        "fps": int(fps),
        "size": [int(size[0]), int(size[1])],
        "seconds_per_still": seconds,
        "total_seconds": reel_frame_count(shots, fps) / fps,
        "quote": " ".join((quote or "").split()),
        "stills": entries,
    }


def write_plan(doc: dict, path: Path) -> Path:
    """Write ``doc`` atomically (validated first, so a bad plan never lands)."""
    _validate(doc, str(path))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return path


def _number(value, what: str, *, low=None, high=None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ReelPlanError(f"{what} is not a number")
    value = float(value)
    if not math.isfinite(value):
        raise ReelPlanError(f"{what} is not finite")
    if low is not None and value < low:
        raise ReelPlanError(f"{what} is below {low}")
    if high is not None and value > high:
        raise ReelPlanError(f"{what} is above {high}")
    return value


def _load_window(doc, what: str) -> Window:
    if not isinstance(doc, dict):
        raise ReelPlanError(f"{what} is not a window")
    return Window(
        _number(doc.get("cx"), f"{what}.cx", low=0.0, high=1.0),
        _number(doc.get("cy"), f"{what}.cy", low=0.0, high=1.0),
        _number(doc.get("zoom"), f"{what}.zoom", low=1.0),
    )


def _validate(doc, where: str) -> list[Shot]:
    """The shots ``doc`` describes; raises ``ReelPlanError`` naming the bad field."""
    if not isinstance(doc, dict):
        raise ReelPlanError(f"{where}: not a JSON object")
    if doc.get("schema") != PLAN_SCHEMA:
        raise ReelPlanError(f"{where}: schema must be {PLAN_SCHEMA!r}")
    if doc.get("stills_kind") != STILLS_KIND:
        raise ReelPlanError(f"{where}: stills_kind must be {STILLS_KIND!r}")
    fps = doc.get("fps")
    if isinstance(fps, bool) or not isinstance(fps, int) or fps <= 0:
        raise ReelPlanError(f"{where}: fps must be a positive whole number")
    size = doc.get("size")
    if (
        not isinstance(size, list)
        or len(size) != 2
        or not all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in size)
    ):
        raise ReelPlanError(f"{where}: size must be [width, height] in pixels")
    quote = doc.get("quote")
    if not isinstance(quote, str) or len(quote) > _MAX_QUOTE_CHARS or "\n" in quote:
        raise ReelPlanError(f"{where}: quote must be one line of text (empty for none)")
    stills = doc.get("stills")
    if not isinstance(stills, list) or not stills:
        raise ReelPlanError(f"{where}: stills must list at least one photo")
    shots, names = [], set()
    for index, entry in enumerate(stills):
        what = f"{where}: still {index + 1}"
        if not isinstance(entry, dict):
            raise ReelPlanError(f"{what} is not an object")
        if entry.get("order") != index + 1:
            raise ReelPlanError(f"{what}: order must be {index + 1} (stills are listed in order)")
        name = entry.get("file")
        if (
            not isinstance(name, str)
            or not name
            or name.startswith(".")
            or "/" in name
            or "\\" in name
        ):
            raise ReelPlanError(f"{what}: file must be a bare file name")
        if name in names:
            raise ReelPlanError(f"{what}: {name} is listed twice")
        names.add(name)
        if not isinstance(entry.get("sha256"), str) or not _SHA256.fullmatch(entry["sha256"]):
            raise ReelPlanError(f"{what} ({name}): sha256 must be 64 lower-case hex digits")
        focus = entry.get("focus")
        if not isinstance(focus, dict) or focus.get("from") not in ("owner", "analysis"):
            raise ReelPlanError(f"{what} ({name}): focus must say where it came from")
        _number(focus.get("x"), f"{what} focus.x", low=0.0, high=1.0)
        _number(focus.get("y"), f"{what} focus.y", low=0.0, high=1.0)
        motion = entry.get("motion")
        if not isinstance(motion, dict) or motion.get("move") not in PLAN_MOVES:
            raise ReelPlanError(f"{what} ({name}): motion.move must be one of {PLAN_MOVES}")
        seconds = _number(entry.get("seconds"), f"{what} seconds")
        if seconds <= 0:
            raise ReelPlanError(f"{what} ({name}): seconds must be positive")
        shots.append(
            Shot(
                motion["move"],
                _load_window(motion.get("start"), f"{what} motion.start"),
                _load_window(motion.get("end"), f"{what} motion.end"),
                seconds,
            )
        )
    return shots


def load_plan(path: Path) -> dict:
    """Read and validate a plan. Raises ``ReelPlanError`` (missing, unreadable or bad)."""
    path = Path(path)
    if not path.is_file():
        raise ReelPlanError(f"no reel plan at {path}: a photo reel renders only from its plan")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReelPlanError(f"{path}: unreadable reel plan ({exc})") from None
    _validate(doc, str(path))
    return doc


def plan_shots_of(doc: dict) -> list[Shot]:
    """The shots a validated plan holds, in order, exactly as written."""
    return _validate(doc, "reel plan")


def verify_stills(doc: dict, folder: Path) -> list[Path]:
    """Each planned still in ``folder``, in plan order, checked against its sha256.
    Raises ``ReelPlanError`` listing every still that is missing or changed."""
    folder = Path(folder)
    paths, problems = [], []
    for entry in doc["stills"]:
        path = folder / entry["file"]
        if not path.is_file():
            problems.append(f"still {entry['order']} {entry['file']} is missing")
        else:
            got = sha256_file(path)
            if got != entry["sha256"]:
                problems.append(
                    f"still {entry['order']} {entry['file']} sha256 {got[:12]}... does not "
                    f"match the plan's {entry['sha256'][:12]}..."
                )
        paths.append(path)
    if problems:
        raise ReelPlanError(
            "the stills do not match the reel plan (" + "; ".join(problems) + "); the reel is "
            "not re-planned after the Approve: run journal-day again for a new plan"
        )
    return paths


def _probe_frames(path: Path) -> int:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
         "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, timeout=_PROBE_TIMEOUT_S,
    )  # fmt: skip
    try:
        return int(proc.stdout.strip().split(",")[0])
    except (ValueError, IndexError):
        raise ReelPlanError(f"could not count the frames of {path}: {proc.stderr.strip()}")


def render_from_plan(plan_path: Path, stills_dir: Path, output: Path) -> Path:
    """Render the reel ``plan_path`` describes from the stills in ``stills_dir``:
    every still checked against its sha256 first, then each rendered with the
    plan's own motion and seconds (no analysis, no planning). The output's frame
    count is read back and must be the plan's. Raises ``ReelPlanError`` for a
    missing or bad plan, a changed still or a render that does not match."""
    doc = load_plan(plan_path)
    shots = plan_shots_of(doc)
    stills = verify_stills(doc, stills_dir)
    fps, size = doc["fps"], tuple(doc["size"])
    out = render_shots(stills, shots, output, fps, size, developed=True)
    want = reel_frame_count(shots, fps)
    got = _probe_frames(out)
    if got != want:
        raise ReelPlanError(f"{out} has {got} frames but the plan makes {want}")
    return out
