"""The reel quote's place rule: a quote that names a place is shown only in that place's county.

The owner refused a "Cliffs of Dooneen" quote on a Donegal reel (Dec 6 2026): Dooneen is
in Kerry. A day reel's quote whose words (the quote's text, and the song or poem title
the reel shows after it) name a specific place is refused unless that place lies in the
clip's county: the county the reel's place line already uses (the clip's GPS, or the
day's county from the notes), never one written into code.

**Which places a quote names** (:func:`places_named`), the union of two sources, so
neither alone can let a place through:

* the AI pick step's own list (the candidate's ``places``: every place its words name,
  ``[]`` when none);
* a scan of the text and the title against the gazetteer the journal day already reads
  for place labels (``photos.gazetteer``, a GeoNames country dump; offline): every run of
  capitalised words, alone or joined by a short joining word (``Cliffs of Dooneen``,
  ``Lake Isle of Innisfree``), that the gazetteer knows as a place.

A country under any name the gazetteer gives it (a GeoNames ``PCL*`` entry, or a country
``regions`` names) is not a specific place, and neither is a common word: an AI-listed
name the gazetteer does not know that is written all in lower case (``sea``, ``the
hills``) is taken as one. A scanned name must start with a capital and is at least
``places.MIN_NAME_LEN`` letters.

**Where each one is** (:func:`outside_county`). Every gazetteer entry under the name
must lie in the clip's county (by the entry's own admin codes, as ``places`` names
regions); a name equal to the county passes. A name in another county, one shared with
a place in another county, or one the gazetteer can't place in any county (an AI-listed
name it does not know, written with a capital) is refused with a reason naming the
place and where it is. With no gazetteer, or no clip county, a quote that names any
place is refused: fail closed.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Tuple, Union

from ..journal_day import places as pl
from ..journal_day import regions as rg

#: Lower-case words that may join the capitalised words of one place name.
_JOINERS = frozenset({"of", "o", "na", "an", "the", "de", "le", "la", "du", "del", "y"})
_WORD = re.compile(r"[^\W\d_][\w'’.-]*")
_COUNTY_PREFIX = re.compile(r"^(county|co\.?)\s+", re.IGNORECASE)
NO_GAZETTEER = (
    "no gazetteer (photos.gazetteer, the GeoNames file the place labels use) to check the "
    "places the quote names"
)


def county_key(county: str) -> str:
    """``County Donegal``, ``Co. Donegal`` and ``Donegal`` alike."""
    return pl.name_key(_COUNTY_PREFIX.sub("", " ".join((county or "").split())))


def _capitalised(word: str) -> bool:
    return word[:1].isupper()


def _titled(name: str) -> str:
    """``name`` with each word capitalised, to scan a name listed in lower case."""
    return " ".join(w[:1].upper() + w[1:] for w in name.split())


def _spans(text: str) -> List[Tuple[int, int, str]]:
    """``(first word, last word, phrase)`` for every name a run of capitalised words in
    ``text`` could be: each stretch of one run, and runs joined by joining words."""
    out: List[Tuple[int, int, str]] = []
    for line in re.split(r"[\n.!?;:,—–\"“”()\[\]]+", text or ""):
        ws = _WORD.findall(line)
        n = len(ws)
        for i in range(n):
            if not _capitalised(ws[i]):
                continue
            j = i
            while j < n:
                if _capitalised(ws[j]):
                    phrase = " ".join(ws[i : j + 1]).strip(".'’-")
                    if len(re.sub(r"\W", "", phrase)) >= pl.MIN_NAME_LEN:
                        out.append((i, j, phrase))
                    j += 1
                elif ws[j].lower().strip("'’") in _JOINERS and j + 1 < n:
                    j += 1  # a joining word: the name may go on past it
                else:
                    break
    return out


def scan(gazetteer: Path, texts: Iterable[str]) -> List[str]:
    """The names in ``texts`` the gazetteer knows as places, longest first where one
    lies inside another (``Lake Isle of Innisfree`` over ``Innisfree``)."""
    found: List[str] = []
    for text in texts:
        spans = _spans(text or "")
        if not spans:
            continue
        known = pl.entries_by_name(gazetteer, [p for _, _, p in spans])
        hits = [(i, j, p) for i, j, p in spans if p in known]
        for i, j, p in hits:
            inside = any(a <= i and j <= b and (a, b) != (i, j) for a, b, _ in hits)
            if not inside:
                found.append(p)
    return _unique(found)


def _unique(names: Iterable[str]) -> List[str]:
    seen, out = set(), []
    for n in names:
        key = pl.name_key(n)
        if key and key not in seen:
            seen.add(key)
            out.append(n)
    return out


def _is_country(name: str, entries) -> bool:
    return bool(rg.country_code(name)) or any(e.is_country for e in entries or ())


def places_named(text: str, source: dict, gazetteer: Optional[Path]) -> List[str]:
    """Every specific place the quote's words and title name: the source's ``places``
    (the AI's list) and the gazetteer scan of the text and ``work``, countries and
    common words aside, as written. Without a gazetteer, the AI's list alone (the
    caller refuses: :data:`NO_GAZETTEER`)."""
    listed = [p for p in (source or {}).get("places") or [] if isinstance(p, str) and p.strip()]
    listed = [" ".join(p.split()) for p in listed]
    if gazetteer is None:
        return _unique(p for p in listed if not rg.country_code(p))
    work = (source or {}).get("work")
    scanned = scan(gazetteer, [text, work if isinstance(work, str) else ""])
    # A scanned name inside one the AI listed is that place ("Dooneen" in "Cliffs of
    # Dooneen"): listed once, as the AI wrote it, and still checked by its parts.
    within = [f" {pl.name_key(p)} " for p in listed]
    scanned = [p for p in scanned if not any(f" {pl.name_key(p)} " in w for w in within)]
    names = _unique([*listed, *scanned])
    known = pl.entries_by_name(gazetteer, names)
    out = []
    for name in names:
        if _is_country(name, known.get(name)):
            continue
        if name not in known and name in listed and not any(c.isupper() for c in name):
            # Not a name the gazetteer knows, and no proper noun: a common word, unless
            # a known place stands inside it ("cliffs of dooneen" is not one).
            if not scan(gazetteer, [_titled(name)]):
                continue
        out.append(name)
    return out


def _where(entries) -> str:
    labels = sorted({rg.label(e.country, e.region) or e.region for e in entries if e.region})
    return " and ".join(labels)


def outside_county(names: Iterable[str], county: str, gazetteer: Optional[Path]) -> List[str]:
    """Why each of ``names`` may not be shown on a clip in ``county``; [] when all may."""
    names = list(names)
    if not names:
        return []
    if gazetteer is None:
        return [f"{NO_GAZETTEER} ({', '.join(repr(n) for n in names)})"]
    clip = county_key(county)
    shown_county = " ".join((county or "").split())
    if not clip:
        return [
            f"{n!r} names a place, and the clip's county is unknown to check it against"
            for n in names
        ]
    known = pl.entries_by_name(gazetteer, names)
    out = []
    for name in names:
        if county_key(name) == clip:
            continue
        entries = known.get(name)
        if not entries:
            parts = scan(gazetteer, [name, _titled(name)])  # "Cliffs of Dooneen": Dooneen
            entries = [e for p in parts for e in pl.entries_by_name(gazetteer, [p]).get(p, [])]
        if not entries:
            out.append(
                f"{name!r} can't be placed in a county by the gazetteer "
                f"(the clip is in {shown_county})"
            )
            continue
        placed = [e for e in entries if e.region]
        if len(placed) < len(entries):
            out.append(
                f"{name!r} can't be placed in a county by the gazetteer"
                + (f" (one {name!r} is in {_where(placed)})" if placed else "")
                + f"; the clip is in {shown_county}"
            )
            continue
        elsewhere = [e for e in placed if county_key(e.region) != clip]
        if elsewhere:
            also = (
                " (a place of that name is in the clip's county too)"
                if len(elsewhere) < len(placed)
                else ""
            )
            out.append(f"{name!r} is in {_where(elsewhere)}, not the clip's {shown_county}{also}")
    return out


def check(
    text: str,
    source: dict,
    *,
    county: Union[str, Callable[[], str]],
    gazetteer: Optional[Path],
) -> Tuple[List[str], List[str]]:
    """``(places named, problems)`` for a quote on a clip in ``county`` (or a callable
    giving it, asked only when the quote names a place). ``problems`` is [] when the
    quote may be shown there."""
    named = places_named(text, source, gazetteer)
    if gazetteer is None:
        return named, [NO_GAZETTEER]
    if not named:
        return named, []
    where = county() if callable(county) else county
    return named, outside_county(named, where or "", gazetteer)
