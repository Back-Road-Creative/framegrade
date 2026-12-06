"""A reel's story version: the same reel sped up to fit the stories' 60 s limit.

Owner, 2026-12-06: "We keep the reel at its full length ... we speed up the reel for
the story." The feeds and YouTube get the reel as approved; a Facebook or Instagram
story of a reel longer than :data:`STORY_MAX_SECONDS` gets the same frames and sound,
sped up evenly (video ``setpts``, sound ``atempo``, pitch kept), never cut. Made once
per approved reel and kept beside it (``<reel>.story.mp4`` and ``.story.json`` with the
reel's sha256), so a later pass reuses it and a changed reel is made again.

A reel that would need more than :data:`STORY_MAX_SPEED` is refused before it is
rendered (:func:`story_length_problems`), so a story never plays too fast to follow.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
from pathlib import Path
from typing import Tuple

#: Facebook Page video stories take 3-60 s and Instagram stories 60 s: one second spare.
STORY_MAX_SECONDS = 59.0
#: The fastest a story is played: past this the opening card and quote go by too fast.
STORY_MAX_SPEED = 2.0
STORY_FPS = 30


def story_speed(seconds: float) -> float:
    """How much faster the story plays: 1.0 for a reel that fits, else the least
    speed (to the hundredth, rounded up) that brings it to :data:`STORY_MAX_SECONDS`."""
    if seconds <= STORY_MAX_SECONDS:
        return 1.0
    return math.ceil(seconds / STORY_MAX_SECONDS * 100) / 100


def story_length_problems(seconds: float) -> list:
    """One sentence when a reel of ``seconds`` would need its story played faster than
    :data:`STORY_MAX_SPEED`, ``[]`` otherwise. The pre-render gate."""
    speed = story_speed(seconds)
    if speed <= STORY_MAX_SPEED:
        return []
    return [
        f"the reel runs {seconds:.1f} s; its story would play {speed:.2f}x "
        f"(at most {STORY_MAX_SPEED:g}x fits {STORY_MAX_SECONDS * STORY_MAX_SPEED:.0f} s)"
    ]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _seconds(path: Path) -> float:
    out = subprocess.run(  # noqa: S603 -- fixed ffprobe argv
        [  # noqa: S607 -- ffprobe from PATH, as the pipeline runs it
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=nw=1:nk=1", str(path),
        ],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return float(out.stdout.strip())


def _has_audio(path: Path) -> bool:
    out = subprocess.run(  # noqa: S603 -- fixed ffprobe argv
        [  # noqa: S607
            "ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
            "stream=index", "-of", "csv=p=0", str(path),
        ],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return bool(out.stdout.strip())


def story_video(path: Path, seconds: float) -> Tuple[Path, float]:
    """``(file, seconds)`` the reel's stories post: the reel itself when it fits, else
    its sped-up version (made now, or reused when made from these same bytes).
    ``ValueError`` for a reel past :data:`STORY_MAX_SPEED`; ``RuntimeError`` when the
    version made does not fit (nothing is kept then)."""
    path = Path(path)
    if seconds <= STORY_MAX_SECONDS:
        return path, seconds
    problems = story_length_problems(seconds)
    if problems:
        raise ValueError(problems[0])
    speed = story_speed(seconds)
    out = path.with_name(f"{path.stem}.story.mp4")
    meta = path.with_name(f"{path.stem}.story.json")
    source_sha = _sha256(path)
    try:
        kept = json.loads(meta.read_text())
        if (
            out.is_file()
            and kept.get("source_sha256") == source_sha
            and kept.get("sha256") == _sha256(out)
        ):
            return out, float(kept["seconds"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(path), "-map", "0:v:0",
           "-vf", f"setpts=PTS/{speed:g},fps={STORY_FPS}", "-c:v", "libx264",
           "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]  # fmt: skip
    if _has_audio(path):
        cmd += ["-map", "0:a:0", "-af", f"atempo={speed:g}", "-c:a", "aac", "-b:a", "192k"]
    cmd += ["-movflags", "+faststart", "-map_metadata", "-1", str(out)]
    subprocess.run(cmd, check=True, capture_output=True)  # noqa: S603
    made = _seconds(out)
    if made > STORY_MAX_SECONDS + 0.5:
        out.unlink(missing_ok=True)
        raise RuntimeError(f"story version runs {made:.1f} s, over {STORY_MAX_SECONDS:g} s")
    meta.write_text(
        json.dumps(
            {"source_sha256": source_sha, "speed": speed, "seconds": made, "sha256": _sha256(out)}
        )
    )
    return out, made
