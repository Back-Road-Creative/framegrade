"""The phone's voice-note transcripts (Samsung Voice Recorder's speech-to-text).

The shape comes from one real file of 2026-12-05; other versions of the app are
not verified. The file is ``Voice 261205_093319_original.txt``: the name carries the
recording's local start time as ``YYMMDD_HHMMSS``. The text is UTF-16 (little or
big endian, with or without a byte-order mark) or UTF-8, and is blocks of an offset
line from the start of the recording (``MM:SS``, or ``H:MM:SS`` for a long one)
followed by the words said from then::

    00:02
    Took a R $11 Marin beach over at the island.
    00:07
    Across from the air beach at a 1/2 hour behind or after low tide

Spaces around a line and blank lines are ignored. Each segment's time is the name's
time (in the day's time zone) plus its offset. A file whose name has no such time
is left out with the reason; a time is never guessed. The words are kept as the
speech-to-text wrote them: the AI cleanup step reads them later.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path

#: ``261205_093319`` in the file name: the recording's local start time.
NAME_STAMP = re.compile(r"(?<!\d)(\d{6})_(\d{6})(?!\d)")
OFFSET = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})")
SUFFIX = ".txt"


@dataclass(frozen=True)
class Segment:
    offset_s: int
    text: str


@dataclass(frozen=True)
class Transcript:
    file: str
    start: datetime  # naive: the phone's local wall time from the file name
    segments: tuple[Segment, ...]

    def segment_times(self, zone: tzinfo) -> list[tuple[datetime, Segment]]:
        """Each segment's aware UTC time: the name's local time in ``zone`` plus the
        segment's offset."""
        start = self.start.replace(tzinfo=zone).astimezone(timezone.utc)
        return [(start + timedelta(seconds=s.offset_s), s) for s in self.segments]


def decode(raw: bytes) -> str:
    """The text of a transcript file: UTF-16 LE/BE by its byte-order mark, else by
    where the NUL bytes of its ASCII characters fall; else UTF-8 (a BOM dropped).
    Raises ``ValueError`` when it is none of these."""
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le")
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8")
    if len(raw) >= 2 and len(raw) % 2 == 0 and b"\x00" in raw:
        odd, even = raw[1::2].count(0), raw[0::2].count(0)
        if odd > even:
            return raw.decode("utf-16-le")
        if even > odd:
            return raw.decode("utf-16-be")
    return raw.decode("utf-8")


def name_time(name: str) -> datetime | None:
    """The local start time in the file name (``YYMMDD_HHMMSS``, 20YY); None when
    the name has none or it is not a real date and time."""
    stamp = NAME_STAMP.search(Path(name).stem)
    if stamp is None:
        return None
    try:
        return datetime.strptime("20" + "".join(stamp.groups()), "%Y%m%d%H%M%S")
    except ValueError:
        return None


def _offset(line: str) -> int | None:
    m = OFFSET.fullmatch(line)
    if m is None:
        return None
    hours, minutes, seconds = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
    if seconds >= 60 or (m.group(1) is not None and minutes >= 60):
        return None
    return hours * 3600 + minutes * 60 + seconds


def parse_body(text: str) -> list[Segment] | None:
    """The segments, in order; None when the text is not a transcript (its first
    non-blank line is not an offset). An offset line earlier than the one before
    it is taken as words, not a new segment; a segment with no words is dropped."""
    blocks: list[tuple[int, list[str]]] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        at = _offset(line)
        if at is not None and (not blocks or at >= blocks[-1][0]):
            blocks.append((at, []))
        elif not blocks:
            return None
        else:
            blocks[-1][1].append(line)
    if not blocks:
        return None
    return [Segment(at, " ".join(words)) for at, words in blocks if words]


def is_transcript(path: Path) -> bool:
    """A ``.txt`` file whose text is offset blocks (whatever its name)."""
    path = Path(path)
    if path.suffix.lower() != SUFFIX or not path.is_file():
        return False
    try:
        return parse_body(decode(path.read_bytes())) is not None
    except (OSError, ValueError):
        return False


def read(path: Path) -> tuple[Transcript | None, str]:
    """``(transcript, "")``, or ``(None, why it is left out)``."""
    path = Path(path)
    try:
        text = decode(path.read_bytes())
    except (OSError, ValueError) as exc:
        return None, f"unreadable ({type(exc).__name__})"
    segments = parse_body(text)
    if segments is None:
        return None, "not a voice-note transcript (no MM:SS offset line first)"
    start = name_time(path.name)
    if start is None:
        return None, "no YYMMDD_HHMMSS recording time in its file name"
    if not segments:
        return None, "no words in it"
    return Transcript(path.name, start, tuple(segments)), ""


def files(path: Path) -> list[Path]:
    """The ``.txt`` files directly in a folder, by name; or the one file given."""
    path = Path(path)
    if path.is_dir():
        return sorted(p for p in path.iterdir() if p.is_file() and p.suffix.lower() == SUFFIX)
    return [path]


def load(paths) -> tuple[list[Transcript], list[str]]:
    """``(transcripts in time order, warnings)`` from transcript files; each one
    left out is named with the reason."""
    out, warnings = [], []
    for path in paths:
        transcript, why = read(path)
        if transcript is None:
            warnings.append(f"voice note {Path(path).name} left out: {why}")
        else:
            out.append(transcript)
    return sorted(out, key=lambda t: (t.start, t.file)), warnings


def notes_text(transcripts) -> str:
    """The recordings as notes text, in time order: each headed by its local start
    time, then its words as the speech-to-text wrote them, one segment a line."""
    return "\n\n".join(
        f"Voice note {t.start:%H:%M}\n" + "\n".join(s.text for s in t.segments)
        for t in sorted(transcripts, key=lambda t: (t.start, t.file))
    )


def day_notes(paths) -> tuple[str, list[str]]:
    """``(notes text, warnings)`` from ``--notes``: each path a plain notes file
    (read as written), a transcript file, or a folder of transcripts (its ``.txt``
    files directly in it). The plain notes come first, in the order given, then the
    transcripts in time order (:func:`notes_text`). A transcript left out, or a
    folder with none, is said in a warning. One plain file alone is its text
    unchanged."""
    plain, found, warnings = [], [], []
    for path in map(Path, paths):
        if path.is_dir():
            inside = files(path)
            if not inside:
                warnings.append(f"notes: no transcripts ({SUFFIX}) in {path.name}")
            found += inside
        elif is_transcript(path):
            found.append(path)
        else:
            plain.append(decode(path.read_bytes()))
    recordings, more = load(found)
    warnings += more
    if not recordings and len(plain) == 1:
        return plain[0], warnings
    parts = [p.strip() for p in plain if p.strip()]
    if recordings:
        parts.append(notes_text(recordings))
    return "\n\n".join(parts), warnings
