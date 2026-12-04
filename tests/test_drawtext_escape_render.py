"""escape_ffmpeg_text output, placed in ``drawtext=...:text='<here>'`` inside a filter graph,
must burn exactly the original string.

FFmpeg reads that text three times: the filter graph (the single quotes), the filter's
option parser (``\\``, ``'`` and ``:``), then drawtext's own expansion (``\\`` and ``%``).
Each case renders the escaped text and compares it, pixel for pixel, with the same string
read from a file with expansion off -- what the reel should show. A quote with an
apostrophe ("There's hope with the sea.") used to break the graph and burn the filter's
own options as text.
"""

import shutil
import subprocess

import pytest

from gomoveshift.pipeline.ffmpeg_filters import FONT_PATH, escape_ffmpeg_text

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

CASES = [
    "There's hope with the sea.",
    "O'Brien",
    "A\\B",
    "C:D",
    "Hwy 17 at 100%",
    "Route {A}",
    "%{pts}",
    "A\\B:C'D%E{F}",
    "a,b;[c]=d",
]


def _frame(tmp_path, drawtext: str) -> bytes:
    cmd = [
        "ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
        "-i", "color=black:s=1000x120:d=1",
        "-vf", f"drawtext=fontfile='{FONT_PATH}':{drawtext}:fontsize=40:fontcolor=white:x=10:y=40",
        "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-",
    ]  # fmt: skip
    return subprocess.run(cmd, check=True, capture_output=True, cwd=tmp_path).stdout


@needs_ffmpeg
@pytest.mark.parametrize("text", CASES)
def test_escaped_text_burns_the_original(tmp_path, text):
    (tmp_path / "want.txt").write_text(text, encoding="utf-8")
    want = _frame(tmp_path, "textfile=want.txt:expansion=none")
    got = _frame(tmp_path, f"text='{escape_ffmpeg_text(text)}'")
    assert got == want, f"{text!r} escaped as {escape_ffmpeg_text(text)!r} burns other text"


@pytest.mark.parametrize(
    ("text", "escaped"),
    [
        ("There's hope", "There\\'\\''s hope"),
        ("A\\B", "A\\\\\\\\B"),
        ("100%", "100\\\\%"),
        ("C:D", "C\\:D"),
        ("Route {A}", "Route \\\\{A\\\\}"),
    ],
)
def test_escape_pins_the_three_level_form(text, escaped):
    """The exact form, so a machine without ffmpeg still catches a regression."""
    assert escape_ffmpeg_text(text) == escaped
