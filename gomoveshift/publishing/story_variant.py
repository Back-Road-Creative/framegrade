"""A reel's story version: the same reel sped up to fit the stories' 60 s limit.

Owner, 2026-12-06: "We keep the reel at its full length ... we speed up the reel for
the story." The feeds and YouTube get the reel as approved; a Facebook or Instagram
story of a reel longer than :data:`STORY_MAX_SECONDS` gets the same frames and sound,
sped up evenly (video ``setpts``, sound ``atempo``, pitch kept), never cut. Made once
per approved reel and kept beside it (``<reel>.story.mp4`` and ``.story.json`` with the
reel's sha256), so a later pass reuses it and a changed reel is made again.

A reel that would need more than :data:`STORY_MAX_SPEED` is refused before it is
rendered (:func:`story_length_problems`), so a story never plays too fast to follow.

A reel that fits in time but not in Meta's story file spec (:func:`story_spec_problems`:
over :data:`STORY_MAX_BYTES`, or not 8-bit 4:2:0 H.264/HEVC) is made again the same way
at speed 1.0, its bitrate capped so the file fits (:func:`story_video_bitrate`). The
Baltimore reel (Dec 7 2026, 37 s, 103.5 MB 10-bit HEVC) died at rupload with
ProcessingFailedError: Instagram stories take "File size: 100MB maximum" (IG User Media,
Story Video Specifications), reels 300 MB, so a reel that posts can still be no story.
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
#: Instagram stories: "File size: 100MB maximum". Five spare.
STORY_MAX_BYTES = 95_000_000
#: Instagram stories: "Video bitrate: VBR, 25Mbps maximum". One spare.
STORY_MAX_VIDEO_BPS = 24_000_000
#: Instagram stories: "Audio bitrate: 128kbps".
STORY_AUDIO_BPS = 128_000
#: What a story file may be as it is: "HEVC or H264 ... 4:2:0 chroma subsampling", 8-bit.
_STORY_CODECS = ("h264", "hevc")
_STORY_PIX_FMT = "yuv420p"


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


def story_video_bitrate(seconds: float) -> int:
    """The video bitrate cap (bps) that keeps a story of ``seconds`` under
    :data:`STORY_MAX_BYTES` with its sound and a tenth spare, never past
    :data:`STORY_MAX_VIDEO_BPS`."""
    fits = int(STORY_MAX_BYTES * 8 * 0.9 / max(seconds, 1.0)) - STORY_AUDIO_BPS
    return min(STORY_MAX_VIDEO_BPS, fits)


def _video_stream(path: Path) -> Tuple[str, str]:
    out = subprocess.run(  # noqa: S603 -- fixed ffprobe argv
        [  # noqa: S607
            "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
            "stream=codec_name,pix_fmt", "-of", "csv=p=0", str(path),
        ],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    codec, _, pix_fmt = out.stdout.strip().partition(",")
    return codec, pix_fmt


def story_spec_problems(path: Path) -> list:
    """Why the file at ``path`` cannot post as a story as it is, ``[]`` when it can:
    over :data:`STORY_MAX_BYTES`, or a video stream that is not 8-bit 4:2:0 H.264/HEVC.
    A file that cannot be probed is a problem (made again to the spec, the safe side)."""
    path = Path(path)
    problems = []
    size = path.stat().st_size
    if size > STORY_MAX_BYTES:
        problems.append(f"{size / 1e6:.1f} MB, over the {STORY_MAX_BYTES / 1e6:.0f} MB story cap")
    try:
        codec, pix_fmt = _video_stream(path)
    except (OSError, subprocess.CalledProcessError) as exc:
        return problems + [f"video stream unreadable: {exc}"]
    if codec not in _STORY_CODECS or pix_fmt != _STORY_PIX_FMT:
        problems.append(f"video is {codec or '?'} {pix_fmt or '?'}, not 8-bit 4:2:0 H.264/HEVC")
    return problems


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
    """``(file, seconds)`` the reel's stories post: the reel itself when it fits the
    story's time and file spec, else its story version -- sped up when too long, re-encoded
    to the spec either way (made now, or reused when made from these same bytes).
    ``ValueError`` for a reel past :data:`STORY_MAX_SPEED`; ``RuntimeError`` when the
    version made does not fit (nothing is kept then)."""
    path = Path(path)
    if seconds <= STORY_MAX_SECONDS and not story_spec_problems(path):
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
            and out.stat().st_size <= STORY_MAX_BYTES
            and kept.get("source_sha256") == source_sha
            and kept.get("sha256") == _sha256(out)
        ):
            return out, float(kept["seconds"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    rate = story_video_bitrate(seconds / speed)
    video_filter = f"fps={STORY_FPS}" if speed == 1.0 else f"setpts=PTS/{speed:g},fps={STORY_FPS}"
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(path), "-map", "0:v:0",
           "-vf", video_filter, "-c:v", "libx264", "-preset", "medium", "-crf", "18",
           "-maxrate", str(rate), "-bufsize", str(2 * rate),
           "-pix_fmt", _STORY_PIX_FMT]  # fmt: skip
    if _has_audio(path):
        cmd += ["-map", "0:a:0"]
        if speed != 1.0:
            cmd += ["-af", f"atempo={speed:g}"]
        cmd += ["-c:a", "aac", "-b:a", str(STORY_AUDIO_BPS), "-ar", "48000"]
    cmd += ["-movflags", "+faststart", "-map_metadata", "-1", str(out)]
    subprocess.run(cmd, check=True, capture_output=True)  # noqa: S603
    made = _seconds(out)
    if made > STORY_MAX_SECONDS + 0.5:
        out.unlink(missing_ok=True)
        raise RuntimeError(f"story version runs {made:.1f} s, over {STORY_MAX_SECONDS:g} s")
    if out.stat().st_size > STORY_MAX_BYTES:
        size = out.stat().st_size
        out.unlink(missing_ok=True)
        raise RuntimeError(f"story version is {size} bytes, over {STORY_MAX_BYTES}")
    meta.write_text(
        json.dumps(
            {"source_sha256": source_sha, "speed": speed, "seconds": made, "sha256": _sha256(out)}
        )
    )
    return out, made
