"""The reel quote's place gate: a quote never names a place the reel is not.

A day reel's quote is a lyric or saying shown over the clip. A line that names a
place (a song about the Cliffs of Dooneen over a Donegal road) tells viewers the
reel is somewhere it is not (owner, 2026-12-06). So a quote that names a place is
refused unless that place is the reel's own place line, its county or its country.

What counts as a place name, mechanically:

- every Irish county (``regions.IRISH_COUNTIES``), always, gazetteer or not;
- every name and ASCII name in the trip's GeoNames country file
  (``photos.gazetteer``) at least :data:`MIN_NAME_CHARS` letters long.

Only capitalised words in the quote are looked at (``down the road`` is no place,
``Down`` mid-line is). A capitalised word that opens the quote or a sentence is
skipped when it is a common English word (:data:`OPENERS`), so ``Down by the
river`` is not County Down. Runs of capitalised words, joined by ``of``, ``the``,
``na`` and the like, are read whole and in every shorter piece, so ``Cliffs of
Dooneen`` is caught by ``Dooneen`` too.

A quote with capitalised words this gate cannot check (no gazetteer set) is
refused too: prevention over reaction (owner, 2026-12-05).
"""

from __future__ import annotations

import functools
import re
import unicodedata
from pathlib import Path
from typing import Iterable, Optional

from ..journal_day.regions import IRISH_COUNTIES

#: Shorter gazetteer names are skipped: two- and three-letter features match words.
MIN_NAME_CHARS = 4
#: Longest run of words read as one name.
MAX_NAME_WORDS = 5
#: Small words a place name may carry between its capitalised words.
JOINERS = frozenset({"of", "the", "na", "an", "de", "le", "la", "on", "upon", "and", "'s"})
#: Words that open a line or sentence capitalised without naming anything.
OPENERS = frozenset(
    """a an and as at be but by come down far for from go god here how i if in is it
    let may my no now o oh on one our out over so some take that the there these they
    this those through til till to up we well what when where while who why will with
    yes you your""".split()
)

_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*", re.UNICODE)
_SENTENCE_END = re.compile(r"[.!?;:]\s*$")


def _norm(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text)
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return " ".join(folded.replace("’", "'").casefold().split())


@functools.lru_cache(maxsize=2)
def _gazetteer_names(path: str, mtime_ns: int, size: int) -> frozenset:
    names = set()
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            cols = line.rstrip("\n").split("\t")
            if len(cols) < 3:
                continue
            for name in (cols[1], cols[2]):
                n = _norm(name)
                if len(n.replace(" ", "")) >= MIN_NAME_CHARS:
                    names.add(n)
    return frozenset(names)


def place_names(gazetteer: Optional[Path]) -> frozenset:
    """Every name the gate treats as a place."""
    names = {_norm(c) for c in IRISH_COUNTIES}
    names |= {f"county {n}" for n in list(names)}
    if gazetteer is not None:
        st = Path(gazetteer).stat()
        names |= _gazetteer_names(str(Path(gazetteer).resolve()), st.st_mtime_ns, st.st_size)
    return frozenset(names)


def _runs(quote: str) -> list:
    """Runs of capitalised words (joiners allowed inside), opening words that are
    common English words dropped."""
    runs, current = [], []
    opening = True
    for m in _WORD.finditer(quote):
        word = m.group(0)
        before = quote[: m.start()]
        if before.strip() == "" or _SENTENCE_END.search(before):
            opening = True
        capital = word[:1].isupper()
        if capital and not (opening and _norm(word) in OPENERS):
            current.append(word)
        elif current and _norm(word) in JOINERS:
            current.append(word)
        else:
            if current:
                runs.append(current)
            current = []
        opening = False
    if current:
        runs.append(current)
    # A run never ends on a joiner.
    out = []
    for run in runs:
        while run and _norm(run[-1]) in JOINERS:
            run = run[:-1]
        if run:
            out.append(run)
    return out


def _pieces(run: list) -> Iterable[str]:
    for size in range(min(len(run), MAX_NAME_WORDS), 0, -1):
        for start in range(0, len(run) - size + 1):
            piece = run[start : start + size]
            if _norm(piece[0]) in JOINERS or _norm(piece[-1]) in JOINERS:
                continue
            yield " ".join(piece)


def _allowed(place: str, country: Optional[str], extra: Iterable[str]) -> set:
    allowed = set()
    for text in [place, country or "", *extra]:
        n = _norm(text)
        if not n:
            continue
        allowed.add(n)
        if n.startswith("county "):
            allowed.add(n[len("county ") :])
        for part in re.split(r"\s*[,·|/]\s*", n):
            if part:
                allowed.add(part)
                if part.startswith("county "):
                    allowed.add(part[len("county ") :])
    return allowed


def quote_place_problems(
    quote: str,
    *,
    place: str,
    country: Optional[str] = None,
    gazetteer: Optional[Path] = None,
    also_allowed: Iterable[str] = (),
) -> list:
    """One sentence per place the quote names that the reel is not, ``[]`` when none.
    ``place`` is the reel's checked place line, ``country`` its journey's country,
    ``gazetteer`` the trip's GeoNames file (``photos.gazetteer``), ``also_allowed``
    any other place the clips were checked at (each clip's county)."""
    quote = " ".join((quote or "").split())
    if not quote:
        return []
    runs = _runs(quote)
    if not runs:
        return []
    if gazetteer is None:
        return [
            f"quote {quote!r} has capitalised words ({', '.join(' '.join(r) for r in runs)}) "
            "whose places cannot be checked: no gazetteer is set (photos.gazetteer)"
        ]
    names = place_names(gazetteer)
    allowed = _allowed(place, country, also_allowed)
    problems, seen = [], set()
    for run in runs:
        for piece in _pieces(run):
            n = _norm(piece)
            if n in names and n not in allowed and n not in seen:
                seen.add(n)
                problems.append(
                    f"quote names {piece!r}, a place this reel is not "
                    f"(the reel's place is {place!r})"
                )
                break  # the longest name in a run is enough to say
    return problems
