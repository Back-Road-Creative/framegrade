"""Gates on a day reel's on-screen words against what is on screen (owner, 2026-12-06).

- The sights card ("Assaranca Waterfall and Granny's Pass", over the flag in place of
  ``Day N``) never names a county the reel is not (:func:`sights_place_problems`).
- No card line points to another time ("coming up", "next", "later"):
  the words describe the shot under them (:func:`time_word_problems`).
- With the reel's shots given (start, end, what each shows), the card names the shot
  on screen while it is up (:func:`card_shot_problems`), and the quote is placed over
  the one shot its approval names, never across a cut (:func:`quote_start_for`).

The sights ("Assaranca Waterfall and Granny's Pass") are places by design, so only a
county is checked: written ``County X`` or ``Co. X``, or a run of capitalised words
that is a county's name alone (``Kerry``, not ``Clare Island``). Whether each sight is
truly where the reel was is checked when the sights are chosen (against the day's
track) and approved; this keeps a line from naming another county outright.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Sequence, Tuple

from ..journal_day.regions import IRISH_COUNTIES

_COUNTY_FORM = re.compile(r"\b(?:county|co\.?)\s+([^\W\d_]+)", re.IGNORECASE | re.UNICODE)
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*", re.UNICODE)


def _norm(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text)
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return " ".join(folded.replace("’", "'").casefold().split())


def _capital_runs(text: str) -> list:
    """Runs of capitalised words, split at any word that is not."""
    runs, current = [], []
    for m in _WORD.finditer(text):
        word = m.group(0)
        if word[:1].isupper():
            current.append(word)
            continue
        if current:
            runs.append(" ".join(current))
        current = []
    if current:
        runs.append(" ".join(current))
    return runs


def _own(place: str) -> set:
    """The reel's place line and each part of it, with and without ``County``."""
    own = set()
    for part in [place, *re.split(r"\s*[,·|/]\s*", place or "")]:
        n = _norm(part)
        if n:
            own.add(n)
            if n.startswith("county "):
                own.add(n[len("county ") :])
    return own


def sights_place_problems(sights: str, *, place: str) -> list:
    """One sentence per county the card's ``sights`` name that is not the reel's
    own ``place`` line, ``[]`` when none."""
    sights = " ".join((sights or "").split())
    if not sights:
        return []
    counties = {_norm(c) for c in IRISH_COUNTIES}
    named = [m.group(1) for m in _COUNTY_FORM.finditer(sights) if _norm(m.group(1)) in counties]
    named += [run for run in _capital_runs(sights) if _norm(run) in counties]
    own = _own(place)
    problems, seen = [], set()
    for name in named:
        n = _norm(name)
        if n not in own and n not in seen:
            seen.add(n)
            problems.append(
                f"sights card names County {name.title()}, which this reel is not "
                f"(the reel's place is {place!r})"
            )
    return problems


#: Words that point the viewer to another time than the shot under them. The card is
#: shown over the reel's first seconds, so "coming up" over the very sight it names is
#: false (owner, 2026-12-06: "it's not coming up, it's right now").
_TIME_WORDS = re.compile(
    r"\b(coming\s+(?:up|next|soon)|up\s+next|next\s+up|still\s+to\s+come|to\s+come|"
    r"stay\s+tuned|wait\s+for\s+it|later(?:\s+on)?|soon|next|ahead|earlier|"
    r"previously|before\s+that|after\s+that)\b",
    re.IGNORECASE,
)


def time_word_problems(text: str, *, what: str = "sights card") -> list:
    """One sentence per word in ``text`` that points to another time, ``[]`` when none."""
    found = []
    for m in _TIME_WORDS.finditer(" ".join((text or "").split())):
        word = " ".join(m.group(0).split()).casefold()
        if word not in found:
            found.append(word)
    return [
        f"{what} says {w!r}: on-screen words name what is on screen at that second, "
        "never what comes later or came before"
        for w in found
    ]


@dataclass(frozen=True)
class Shot:
    """One stretch of the reel, in seconds from its start, and what it shows."""

    start: float
    end: float
    label: str


MAX_SHOT_LABEL_CHARS = 60


def parse_shots(value: Any, *, name: str = "shots") -> Tuple[Shot, ...]:
    """The request's ``shots``: a list of ``{"start", "end", "label"}``, in order, each
    starting where the one before ended (0.05 s tolerance), the first at 0, labels
    unique. ``ValueError`` names what is wrong."""
    if not isinstance(value, list) or not value:
        raise ValueError(f"{name} must be a non-empty list of shots")
    shots, seen = [], set()
    for i, row in enumerate(value):
        if not isinstance(row, dict) or set(row) != {"start", "end", "label"}:
            raise ValueError(f"{name}[{i}] must have exactly start, end and label")
        start, end, label = row["start"], row["end"], row["label"]
        if not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            for v in (start, end)
        ):
            raise ValueError(f"{name}[{i}]: start and end must be numbers of seconds")
        if not isinstance(label, str) or not label.strip() or len(label) > MAX_SHOT_LABEL_CHARS:
            raise ValueError(
                f"{name}[{i}]: label must be words of at most {MAX_SHOT_LABEL_CHARS} characters"
            )
        label = " ".join(label.split())
        expected = shots[-1].end if shots else 0.0
        if abs(float(start) - expected) > 0.05 or float(end) <= float(start):
            raise ValueError(
                f"{name}[{i}] ({label!r}) runs {start}-{end} s; it must start at "
                f"{expected:g} s and end after it starts"
            )
        if _norm(label) in seen:
            raise ValueError(f"{name}[{i}]: label {label!r} is used twice")
        seen.add(_norm(label))
        shots.append(Shot(float(start), float(end), label))
    return tuple(shots)


def _under(shots: Sequence[Shot], start: float, end: float) -> list:
    return [s for s in shots if s.start < end and s.end > start]


def card_shot_problems(card: str, shots: Sequence[Shot], card_seconds: float) -> list:
    """The card names each shot on screen while it is up: one sentence per shot under
    the card's ``card_seconds`` whose label the card's words do not contain."""
    words = _norm(card)
    return [
        f"the card {card!r} is over {s.label!r} ({s.start:g}-{min(s.end, card_seconds):g} s) "
        "but does not name it"
        for s in _under(shots, 0.0, card_seconds)
        if _norm(s.label) not in words
    ]


def quote_start_for(
    label: str,
    shots: Sequence[Shot],
    *,
    card_seconds: float,
    gap: float,
    seconds: float,
) -> float:
    """When the quote starts: centred in the shot named ``label``, its whole
    ``seconds`` inside that shot (never across a cut) and starting at least ``gap``
    after the card. ``ValueError`` for a label no shot has, or a shot too short."""
    want = _norm(label)
    shot = next((s for s in shots if _norm(s.label) == want), None)
    if shot is None:
        names = ", ".join(repr(s.label) for s in shots)
        raise ValueError(f"the quote's shot {label!r} is not one of the reel's shots ({names})")
    earliest = max(shot.start, card_seconds + gap)
    room = shot.end - earliest
    if room < seconds:
        raise ValueError(
            f"the quote needs {seconds:g} s inside {shot.label!r}, which has "
            f"{max(0.0, room):.1f} s clear of the card"
        )
    return round(earliest + (room - seconds) / 2, 2)
