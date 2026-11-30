"""Deterministic checks on a journal-day draft, before anything is written to publish.

``errors`` stop the run (no picks folder, no captions). ``warnings`` go on the
review page. Every rule here is one of the owner's own: his words only, nothing
added, both units, no faces, place first, then hashtags.
"""

from __future__ import annotations

import re

MAX_PHOTOS = 10

COUNTIES = {
    "Antrim",
    "Armagh",
    "Carlow",
    "Cavan",
    "Clare",
    "Cork",
    "Derry",
    "Donegal",
    "Down",
    "Dublin",
    "Fermanagh",
    "Galway",
    "Kerry",
    "Kildare",
    "Kilkenny",
    "Laois",
    "Leitrim",
    "Limerick",
    "Longford",
    "Louth",
    "Mayo",
    "Meath",
    "Monaghan",
    "Offaly",
    "Roscommon",
    "Sligo",
    "Tipperary",
    "Tyrone",
    "Waterford",
    "Westmeath",
    "Wexford",
    "Wicklow",
}

BROCHURE = (
    "stunning",
    "breathtaking",
    "nestled",
    "hidden gem",
    "must-see",
    "must see",
    "iconic",
    "picturesque",
    "majestic",
    "awe-inspiring",
    "tapestry",
    "boasts",
)

# Number + unit. Order matters: longer spellings first so "miles" is not read as "mi".
_UNIT = re.compile(
    r"(\d[\d,]*(?:\.\d+)?)\s*(kilometres|kilometers|kilometre|kilometer|km|metres|meters|metre|meter|m"
    r"|miles|mile|mi|feet|foot|ft|°\s?C|°\s?F|degrees C|degrees F)\b",
    re.IGNORECASE,
)
_FAMILY = {
    "km": "metric",
    "kilometre": "metric",
    "kilometer": "metric",
    "kilometres": "metric",
    "kilometers": "metric",
    "m": "metric",
    "metre": "metric",
    "meter": "metric",
    "metres": "metric",
    "meters": "metric",
    "mi": "imperial",
    "mile": "imperial",
    "miles": "imperial",
    "ft": "imperial",
    "foot": "imperial",
    "feet": "imperial",
    "°c": "celsius",
    "degrees c": "celsius",
    "°f": "fahrenheit",
    "degrees f": "fahrenheit",
}
_PAIRS = {
    "metric": "imperial",
    "imperial": "metric",
    "celsius": "fahrenheit",
    "fahrenheit": "celsius",
}
_NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
_CONVERSIONS = (0.621371, 1.609344, 3.28084, 0.3048)
_RANGE_START = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:to|-|–)\s*$")
_PRONOUNS = {"I", "I'm", "I'd", "I've", "I'll"}


def _num(text: str) -> float:
    return float(text.replace(",", ""))


def _norm(text: str) -> str:
    return text.replace("’", "'").replace("‘", "'")


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def _numbers(text: str) -> list[float]:
    out = []
    for m in _NUMBER.finditer(text):
        try:
            out.append(_num(m.group()))
        except ValueError:
            pass
    return out


def _is_conversion(value: float, sources: list[float]) -> bool:
    for s in sources:
        for k in _CONVERSIONS:
            target = s * k
            if target and abs(value - target) <= max(
                0.06 * abs(target), 0.5 if target < 10 else 1.0
            ):
                return True
        if abs(value - (s * 9 / 5 + 32)) <= 1.5 or abs(value - (s - 32) * 5 / 9) <= 1.0:
            return True
    return False


def unit_problems(text: str) -> list[str]:
    """Sentences with a measurement in one system but not the other."""
    out = []
    for sentence in _sentences(_norm(text)):
        families = {_unit_family(m.group(2)) for m in _UNIT.finditer(sentence)}
        families.discard("")
        for fam in sorted(families):
            if _PAIRS[fam] not in families:
                out.append(f"needs both units: {sentence.strip()[:120]}")
                break
    return out


def _unit_family(unit: str) -> str:
    return _FAMILY.get(re.sub(r"\s+", " ", unit.lower()).replace("° ", "°"), "")


def added_numbers(text: str, notes: str) -> list[str]:
    """Numbers in the draft that are not in the notes. A number with a unit may
    also be the other-unit conversion of a notes number; a bare number may not."""
    text, sources = _norm(text), _numbers(_norm(notes))
    known = {round(v, 3) for v in sources}
    with_unit = set()
    for m in _UNIT.finditer(text):
        with_unit.add(m.start(1))
        low = _RANGE_START.search(text[: m.start()])
        if low:  # the "8" of "8 to 9°C" carries the same unit
            with_unit.add(low.start(1))
    out = set()
    for m in _NUMBER.finditer(text):
        value = _num(m.group())
        if round(value, 3) in known:
            continue
        if m.start() in with_unit and _is_conversion(value, sources):
            continue
        out.add(m.group())
    return sorted(out)


def _fmt(value: float) -> str:
    if value >= 100:
        value = round(value, -1)
    elif value >= 10:
        value = round(value)
    else:
        value = round(value, 1)
    return f"{value:,.0f}" if value >= 10 or value == int(value) else f"{value:.1f}"


def _convert(value: float, unit: str) -> str:
    u = re.sub(r"\s+", " ", unit.lower()).replace("° ", "°")
    if u in ("km", "kilometre", "kilometer", "kilometres", "kilometers"):
        miles = value * 0.621371
        return f"{_fmt(miles)} mile" + ("" if miles == 1 else "s")
    if u in ("m", "metre", "meter", "metres", "meters"):
        return f"{_fmt(value * 3.28084)} feet"
    if u in ("mi", "mile", "miles"):
        return f"{_fmt(value * 1.609344)} km"
    if u in ("ft", "foot", "feet"):
        return f"{_fmt(value * 0.3048)} m"
    if u in ("°c", "degrees c"):
        return f"{round(value * 9 / 5 + 32)}°F"
    return f"{round((value - 32) * 5 / 9)}°C"


def add_units(text: str) -> str:
    """Add the other unit after any measurement whose sentence lacks it
    ("2 km" -> "2 km (about 1.2 miles)"). Used when no model tidies the notes."""
    parts = re.split(r"((?<=[.!?])\s+|\n+)", text)
    for i in range(0, len(parts), 2):
        sentence = parts[i]
        matches = list(_UNIT.finditer(sentence))
        families = {_unit_family(m.group(2)) for m in matches} - {""}
        for m in reversed(matches):
            fam = _unit_family(m.group(2))
            if fam and _PAIRS[fam] not in families:
                conv = _convert(_num(m.group(1)), m.group(2))
                low = _RANGE_START.search(sentence[: m.start()])
                if low:  # "8 to 9°C" -> "(about 46 to 48°F)"
                    first = re.match(r"[\d,.]+", _convert(_num(low.group(1)), m.group(2))).group()
                    conv = f"{first} to {conv}"
                sentence = f"{sentence[: m.end()]} (about {conv}){sentence[m.end() :]}"
        parts[i] = sentence
    return "".join(parts)


def added_names(text: str, allowed: str) -> list[str]:
    """Capitalised words mid-sentence that the notes, facts and places never use."""
    hay = _norm(allowed).lower()
    out = set()
    for sentence in _sentences(_norm(text)):
        words = re.findall(r"[A-Za-zÀ-ÿ][\w'À-ÿ-]*", sentence)
        for w in words[1:]:
            if not w[0].isupper() or w in _PRONOUNS:
                continue
            core = w[:-2] if w.endswith("'s") else w
            if core.lower() not in hay:
                out.add(w)
    return sorted(out)


def check(
    draft, candidates, notes: str, facts: str = "", places: str = ""
) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    by_id = {p.id: p for p in candidates}
    placed = [pid for para in draft.paragraphs for pid in para["photos"]]

    if not draft.heading:
        errors.append("no heading")
    if not any(para["text"] for para in draft.paragraphs):
        errors.append("no text")
    bad = [pid for pid in placed if pid not in by_id]
    if bad:
        errors.append(f"photo labels that don't exist: {', '.join(bad)}")
    repeats = sorted({pid for pid in placed if placed.count(pid) > 1})
    if repeats:
        errors.append(f"photos used twice: {', '.join(repeats)}")
    if not placed:
        errors.append("no photos placed")
    if len(set(placed)) > MAX_PHOTOS:
        errors.append(f"{len(set(placed))} photos; the journal takes at most {MAX_PHOTOS}")
    faced = sorted(set(placed) & set(draft.faces))
    if faced:
        errors.append(f"photos with a face placed: {', '.join(faced)}")

    words = "\n".join(
        [draft.heading, draft.social_text, draft.place_line]
        + [para["text"] for para in draft.paragraphs]
    )
    for problem in unit_problems(words):
        errors.append(problem)
    extra = added_numbers(words, notes)
    if extra:
        errors.append(f"numbers not in the notes: {', '.join(extra)}")
    names = added_names(words, "\n".join([notes, facts, places, draft.county, draft.area]))
    if names:
        errors.append(f"names not in the notes or facts: {', '.join(names)}")
    lowered = words.lower()
    brochure = [w for w in BROCHURE if w in lowered]
    if brochure:
        errors.append(f"brochure words: {', '.join(brochure)}")

    if draft.county and draft.county not in COUNTIES:
        errors.append(f"county {draft.county!r} is not an Irish county")
    if not draft.county:
        warnings.append("no county: the hashtags will have #Ireland and the area only")
    if not draft.place_line:
        errors.append("no place line: captions start with the place")

    for pid in placed:
        p = by_id.get(pid)
        if p and p.faces:
            warnings.append(f"{pid}: OpenCV saw {p.faces} possible face(s); look before posting")
    shapes = {by_id[pid].portrait for pid in placed if pid in by_id}
    if len(shapes) > 1:
        warnings.append(
            "mixed portrait and landscape photos: the instagram/ folder has 4:3 crops of the portrait ones"
        )
    return errors, warnings


def caption_problems(caption: str, place_line: str) -> list[str]:
    out = []
    if not caption.startswith(place_line):
        out.append("caption must start with the place")
    out += unit_problems(caption)
    tags = re.findall(r"#\w+", caption)
    if not tags or tags[0] != "#Ireland":
        out.append("hashtags must start with #Ireland")
    tail = caption.rstrip().split("\n")[-1]
    if not tail.startswith("#"):
        out.append("hashtags must come last")
    return out
