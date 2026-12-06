"""The coming-up sights' county gate: a day reel's ``coming_up`` line never names a
county the reel is not (owner, 2026-12-06).

The sights ("Assaranca Waterfall and Granny's Pass") are places by design, so only a
county is checked: written ``County X`` or ``Co. X``, or a run of capitalised words
that is a county's name alone (``Kerry``, not ``Clare Island``). Whether each sight is
truly where the reel was is checked when the sights are chosen (against the day's
track) and approved; this keeps a line from naming another county outright.
"""

from __future__ import annotations

import re
import unicodedata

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
    """One sentence per county the coming-up ``sights`` name that is not the reel's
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
                f"coming-up line names County {name.title()}, which this reel is not "
                f"(the reel's place is {place!r})"
            )
    return problems
