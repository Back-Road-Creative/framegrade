"""Offline place matching: photo GPS to the names of places the notes mention.

The gazetteer is a GeoNames country dump (tab-separated, e.g. ``IE.txt`` from the
``IE.zip`` file in the GeoNames export dump, CC BY 4.0), read from disk.
Nothing here touches the network. A place counts as "named in the notes" when
its name, ascii name or an alternate name of 4+ letters appears in the notes as
whole words. Each photo with GPS takes the nearest such place within
``NOTE_PLACE_KM``; failing that, nothing (it is never given a place the notes
don't name, so the AI step can't be handed a fact Joe didn't write).

``locate`` reads the same file's country codes (column 9) and admin codes to say
which country and region each photo was taken in (the nearest gazetteer entry
within ``REGION_KM`` whose admin row names a region, at the levels
``regions.STYLES`` gives for that country: an Irish county, a US state, ...). It
is how a day whose notes name no region or place, such as a recap day, still
gets its region and a place line. Any country's dump works (``US.txt``,
``CA.txt``, ``IE.txt``, or several concatenated).

``check_place_names`` is the owner's rule for every place name shown publicly:
named in the notes, facts or places, and, where the gazetteer knows the name
and a placed photo has GPS, within ``NOTE_PLACE_KM`` of one of those photos.
"""

from __future__ import annotations

import functools
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import regions as rg

NOTE_PLACE_KM = 4.0
MIN_NAME_LEN = 4
REGION_KM = 15.0
_GRID = 10  # cells per degree for the region lookup


@dataclass(frozen=True)
class Place:
    name: str
    lat: float
    lon: float
    #: Where the notes first name it (character offset in the normalised notes).
    at: int = -1


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9áéíóú' ]+", " ", text.lower().replace("’", "'"))


def places_in_notes(gazetteer: Path, notes: str) -> list[Place]:
    """Gazetteer entries whose names appear in the notes, as written there."""
    hay = f" {' '.join(_norm(notes).split())} "
    found: dict[str, Place] = {}
    with open(gazetteer, encoding="utf-8") as fh:
        for line in fh:
            cols = line.rstrip("\n").split("\t")
            if len(cols) < 6:
                continue
            try:
                lat, lon = float(cols[4]), float(cols[5])
            except ValueError:
                continue
            names = {cols[1], cols[2], *cols[3].split(",")}
            for name in names:
                name = name.strip()
                key = " ".join(_norm(name).split())
                if len(key.replace(" ", "")) < MIN_NAME_LEN:
                    continue
                if f" {key} " in hay:
                    # Keep the first entry per spelling; a name shared by two
                    # townlands keeps both, keyed apart by position.
                    at = hay.index(f" {key} ")
                    found.setdefault(f"{key}@{lat:.2f},{lon:.2f}", Place(cols[1], lat, lon, at))
    return list(found.values())


#: ``photo.place_source`` values.
BY_GPS = "gps"
BY_COUNTY = "county"  # no fix near a named place: the day's county (or the journey's base county)
GPS_FAR = "gps: no place the notes name within 4 km"


def assign(photos, note_places: list[Place]) -> None:
    """Place by coordinates only: a photo with a fix (``track``: the GPX track, a voice
    note, or Google) takes the nearest place the notes name within ``NOTE_PLACE_KM``,
    or, when none is that near, no place (its county stands). The notes give the names
    a place may be called, never where a photo is: a photo with no fix is not placed
    (the day's county)."""
    for p in photos:
        if not p.gps or not note_places:
            continue
        best = min(note_places, key=lambda pl: haversine_km(p.gps, (pl.lat, pl.lon)))
        if haversine_km(p.gps, (best.lat, best.lon)) <= NOTE_PLACE_KM:
            p.place = best.name
            p.place_source = BY_GPS
        else:
            p.place = None
            p.place_source = GPS_FAR


@dataclass
class _Index:
    rows: list = field(default_factory=list)  # (lat, lon, cc, a1, a2)
    adm1: dict = field(default_factory=dict)  # (cc, a1) -> name
    adm2: dict = field(default_factory=dict)  # (cc, a1, a2) -> name
    codes: Counter = field(default_factory=Counter)
    grid: dict = field(default_factory=dict)  # cell -> [row index]


@functools.lru_cache(maxsize=2)
def _load(path: str, mtime_ns: int, size: int) -> _Index:
    index = _Index()
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            cols = line.rstrip("\n").split("\t")
            if len(cols) < 12:
                continue
            try:
                lat, lon = float(cols[4]), float(cols[5])
            except ValueError:
                continue
            code, cc, a1, a2 = cols[7], cols[8].strip().upper(), cols[10], cols[11]
            if code == "ADM1":
                index.adm1[(cc, a1)] = cols[1]
            elif code == "ADM2":
                index.adm2[(cc, a1, a2)] = cols[1]
            if cc:
                index.codes[cc] += 1
            cell = (math.floor(lat * _GRID), math.floor(lon * _GRID))
            index.grid.setdefault(cell, []).append(len(index.rows))
            index.rows.append((lat, lon, cc, a1, a2))
    return index


def _index(gazetteer: Path) -> _Index:
    st = Path(gazetteer).stat()
    return _load(str(Path(gazetteer).resolve()), st.st_mtime_ns, st.st_size)


def _row_region(index: _Index, row, country: str) -> str:
    """The region a gazetteer row lies in, named the way ``country`` names it."""
    _, _, cc, a1, a2 = row
    style = rg.style(country)
    for level in style.levels:
        name = index.adm2.get((cc, a1, a2)) if level == "ADM2" else index.adm1.get((cc, a1))
        if not name:
            continue
        name = rg.bare(country, name)
        if style.regions and name not in style.regions:
            continue
        return name
    return ""


def _nearest(index: _Index, point, accept) -> object:
    """The value ``accept(row)`` gives for the nearest row within REGION_KM for
    which it is truthy; "" when there is none."""
    lat, lon = point
    reach = math.ceil(REGION_KM / 111.0 * _GRID / max(0.2, math.cos(math.radians(lat))))
    cy, cx = math.floor(lat * _GRID), math.floor(lon * _GRID)
    best, best_km = "", REGION_KM
    for dy in range(-reach, reach + 1):
        for dx in range(-reach, reach + 1):
            for i in index.grid.get((cy + dy, cx + dx), ()):
                row = index.rows[i]
                km = haversine_km((lat, lon), (row[0], row[1]))
                if km <= best_km:
                    value = accept(row)
                    if value:
                        best, best_km = value, km
    return best


def country_by_gps(gazetteer: Path, points) -> str:
    """The country most of these points are in (by the nearest entry's country
    code); failing that, the country most of the gazetteer's rows are in. ""
    when the file has no country codes or the code is not in ``regions.COUNTRIES``."""
    index = _index(gazetteer)
    counts: Counter = Counter()
    for pt in [p for p in points if p]:
        cc = _nearest(index, pt, lambda row: row[2])
        if cc:
            counts[cc] += 1
    if counts:
        return rg.country_name(sorted(counts, key=lambda c: (-counts[c], c))[0])
    if index.codes:
        return rg.country_name(index.codes.most_common(1)[0][0])
    return ""


def regions_by_gps(gazetteer: Path, points, country: str) -> list[str]:
    """The regions of ``country`` these GPS points fall in, most points first
    (ties by name), bare (``Cork``, ``North Carolina``)."""
    points = [pt for pt in points if pt]
    if not points:
        return []
    index = _index(gazetteer)
    cc = rg.country_code(country)
    counts: dict[str, int] = {}
    for pt in points:
        region = _nearest(
            index,
            pt,
            lambda row: (not cc or not row[2] or row[2] == cc) and _row_region(index, row, country),
        )
        if region:
            counts[region] = counts.get(region, 0) + 1
    return sorted(counts, key=lambda c: (-counts[c], c))


def admin_names(gazetteer: Path, country: str) -> set[str]:
    """Every first- and second-level admin region of ``country`` the gazetteer
    names (bare), for checking a region given by hand or by the model."""
    index = _index(gazetteer)
    cc = rg.country_code(country)
    names = [n for (c, _), n in index.adm1.items() if not cc or c == cc]
    names += [n for (c, _, _), n in index.adm2.items() if not cc or c == cc]
    return {rg.bare(country, n) for n in names}


def entries_named(gazetteer: Path, names) -> dict[str, list[tuple[float, float]]]:
    """Gazetteer positions for each of ``names`` (name, ascii name or alternate
    name equal to it, case and punctuation aside). A name the file lacks is absent."""
    wanted = {" ".join(_norm(n).split()): n for n in names if n.strip()}
    found: dict[str, list[tuple[float, float]]] = {}
    if not wanted:
        return found
    with open(gazetteer, encoding="utf-8") as fh:
        for line in fh:
            cols = line.rstrip("\n").split("\t")
            if len(cols) < 6:
                continue
            spellings = {
                " ".join(_norm(n).split()) for n in (cols[1], cols[2], *cols[3].split(","))
            }
            hits = spellings & wanted.keys()
            if not hits:
                continue
            try:
                pos = (float(cols[4]), float(cols[5]))
            except ValueError:
                continue
            for key in hits:
                found.setdefault(wanted[key], []).append(pos)
    return found


# A run of capitalised words, as a place name is written ("Sheep's Head",
# "Blowing Rock", "Dún Chaoin"); lower-case joining words end a run.
_NAME_RUN = re.compile(r"[A-ZÀ-Ý][\w'’.-]*(?:\s+[A-ZÀ-Ý][\w'’.-]*)*")


def _whole(phrase: str, hay: str) -> bool:
    key = " ".join(_norm(phrase).split())
    return bool(key) and f" {key} " in hay


def _lower_use(run: str, allowed: str) -> bool:
    return re.search(r"(?<![\w'’])" + re.escape(run.lower()) + r"(?![\w'’])", allowed) is not None


def check_place_names(
    text: str,
    allowed: str,
    gazetteer: Path | None = None,
    points=(),
    exempt=(),
    skip_first_word: bool = False,
    text_check: bool = True,
) -> list[str]:
    """Why each place name in ``text`` may not be shown, or [] when all pass.

    Each run of capitalised words must appear (as whole words) in ``allowed``
    (the notes, facts and places). A run the gazetteer knows must also lie
    within NOTE_PLACE_KM of one of ``points`` (the placed photos' GPS) when
    there are any. ``exempt`` names (the country, region and area lines) pass
    the distance test. ``skip_first_word`` leaves out a sentence's first word
    (a photo description starts with a capital that is no name). With
    ``text_check`` false only the distance test runs (the caller checks the
    words some other way)."""
    hay = f" {' '.join(_norm(allowed).split())} "
    exempt_keys = {" ".join(_norm(e).split()) for e in exempt if e}
    runs = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        found = _NAME_RUN.findall(sentence.strip())
        # A run the notes or facts name whole ("Assaranca Waterfall") is a name,
        # first word and all: cut, its tail can match some other place.
        if (
            skip_first_word
            and found
            and sentence.strip().startswith(found[0])
            and not _whole(found[0].strip(" ."), hay)
        ):
            first, _, rest = found[0].partition(" ")
            found = ([rest] if rest else []) + found[1:]
        runs += [r.strip(" .") for r in found if r.strip(" .")]
    # A word his notes use in lower case ("moving his sheep") is a word, not a place,
    # though a label starts it with a capital ("Sheep"): Day 21's matched a townland.
    runs = [r for r in runs if r.lower() == r or not _lower_use(r, allowed)]
    problems = []
    unknown = [
        r for r in runs if not _whole(r, hay) and " ".join(_norm(r).split()) not in exempt_keys
    ]
    if text_check:
        problems += [f"{r!r} is not named in the notes or facts" for r in unknown]
    points = [p for p in points if p]
    checkable = [
        r for r in runs if r not in unknown and " ".join(_norm(r).split()) not in exempt_keys
    ]
    if gazetteer and points and checkable:
        for name, spots in entries_named(gazetteer, checkable).items():
            near = min(haversine_km(p, s) for p in points for s in spots)
            if near > NOTE_PLACE_KM:
                problems.append(
                    f"{name!r} is {near:.0f} km from the nearest placed photo "
                    f"(more than {NOTE_PLACE_KM:g} km)"
                )
    return problems


def named_places(text: str, gazetteer: Path | None, exempt=(), skip_first_word: bool = False):
    """The runs of capitalised words in ``text`` that the gazetteer knows as places
    (``exempt`` names, such as the day's country and region, aside). A photo with no
    GPS from either source may claim none of them."""
    if not gazetteer or not text:
        return []
    exempt_keys = {" ".join(_norm(e).split()) for e in exempt if e}
    runs = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        found = _NAME_RUN.findall(sentence.strip())
        if skip_first_word and found and sentence.strip().startswith(found[0]):
            first, _, rest = found[0].partition(" ")
            found = ([rest] if rest else []) + found[1:]
        runs += [r.strip(" .") for r in found if r.strip(" .")]
    runs = [r for r in runs if " ".join(_norm(r).split()) not in exempt_keys]
    known = entries_named(gazetteer, runs) if runs else {}
    return [r for r in runs if r in known]


@dataclass(frozen=True)
class Entry:
    """One gazetteer entry for a name: the region it lies in (bare, ``""`` when its
    admin codes name none), its country, and its GeoNames feature code."""

    region: str
    country: str
    feature: str

    @property
    def is_country(self) -> bool:
        """A country itself (GeoNames ``PCL*``: an independent state, a dependency...)."""
        return self.feature.startswith("PCL")


def name_key(name: str) -> str:
    """The comparison key every name lookup here uses (case and punctuation aside)."""
    return " ".join(_norm(name).split())


@functools.lru_cache(maxsize=2)
def _load_names(path: str, mtime_ns: int, size: int) -> dict[str, tuple[Entry, ...]]:
    index = _load(path, mtime_ns, size)
    names: dict[str, list[Entry]] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            cols = line.rstrip("\n").split("\t")
            if len(cols) < 12:
                continue
            cc = cols[8].strip().upper()
            country = rg.country_name(cc)
            region = _row_region(index, (0.0, 0.0, cc, cols[10], cols[11]), country)
            entry = Entry(region, country, cols[7])
            for key in {name_key(n) for n in (cols[1], cols[2], *cols[3].split(","))}:
                if key:
                    names.setdefault(key, []).append(entry)
    return {k: tuple(v) for k, v in names.items()}


def entries_by_name(gazetteer: Path, names) -> dict[str, list[Entry]]:
    """For each of ``names`` the gazetteer knows (name, ascii name or an alternate name
    equal to it, case and punctuation aside), every entry under it with the region its
    own admin codes put it in (``regions.STYLES`` names it, as :func:`regions_by_gps`
    does). A name the file lacks is absent. Offline: the file is all it reads, once
    while it is unchanged."""
    st = Path(gazetteer).stat()
    index = _load_names(str(Path(gazetteer).resolve()), st.st_mtime_ns, st.st_size)
    found: dict[str, list[Entry]] = {}
    for n in names:
        key = name_key(n) if isinstance(n, str) else ""
        if key in index:
            found[n] = list(index[key])
    return found
