"""Deterministic checks on a journal-day draft, before anything is written to publish.

``errors`` stop the run (no picks folder, no captions). ``warnings`` go on the
review page. Every rule here is one of the owner's own: his words only, nothing
added, both units, no faces, place first, then hashtags (the country's first).
``word_diff`` and ``inserted_words`` show the owner what the tidy-up changed.
"""

from __future__ import annotations

import difflib
import re

from . import regions as rg

MAX_PHOTOS = 10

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

# Spoken-dictation tells: narrating the moment, talking to the assistant, filler.
# A written journal says none of these; a hit sends the draft back once.
RUN_WORDS = 8  # a shared run this long with NOTES is a copy, not a rewrite
_DICTATION = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\bI(?:'|\u2019)?m (?:out )?(?:right )?here\b",  # "I'm out here"
        r"\b(?:now|currently),? I(?:'|\u2019)?m\b",  # "now I'm headed"
        r"\bright now\b",
        r"\bI(?:'|\u2019)?m (?:standing|sitting|looking|walking|driving|heading|headed)\b",
        r"\bI (?:got|took|grabbed) (?:a|some) (?:picture|photo|shot|video)s? of\b",
        r"\b(?:we|you)(?:'|\u2019)?ll have to (?:figure|look|check|find)\b",
        r"\b(?:um+|uh+|you know|gonna|wanna)\b",
    )
)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text.lower().replace("\u2019", "'"))


def transcribed(paragraphs, notes: str) -> list[str]:
    """Sentences that read as dictation, not written prose.

    A sentence is flagged when it shares a run of ``RUN_WORDS`` words with
    NOTES, or carries a spoken tell (present-progressive narration of the moment,
    a remark to the assistant, filler). ``paragraphs`` are draft paragraphs
    (``{"text": ...}``) or plain strings. [] when the draft reads as written."""
    note_words = _words(notes)
    runs = {tuple(note_words[i : i + RUN_WORDS]) for i in range(len(note_words) - RUN_WORDS + 1)}
    out: list[str] = []
    for para in paragraphs:
        text = para.get("text", "") if isinstance(para, dict) else str(para)
        for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
            if not sentence:
                continue
            w = _words(sentence)
            copied = any(tuple(w[i : i + RUN_WORDS]) in runs for i in range(len(w) - RUN_WORDS + 1))
            if copied or any(t.search(sentence) for t in _DICTATION):
                out.append(sentence)
    return out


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
# "4 foot pedals" counts pedals, not a length: a singular "foot" followed by one of
# these words is a compound noun, so it is no measurement and needs no other unit.
_FOOT_COMPOUNDS = frozenset(
    """pedal pedals path paths bridge bridges traffic passenger passengers soldier
    soldiers print prints pump pumps rest rests brake brakes spa spas massage""".split()
)
_NEXT_WORD = re.compile(r"\s*([A-Za-z]+)")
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
        families = {_unit_family(m.group(2)) for m in _measurements(sentence)}
        families.discard("")
        for fam in sorted(families):
            if _PAIRS[fam] not in families:
                out.append(f"needs both units: {sentence.strip()[:120]}")
                break
    return out


def _unit_family(unit: str) -> str:
    return _FAMILY.get(re.sub(r"\s+", " ", unit.lower()).replace("° ", "°"), "")


def _measurements(text: str) -> list[re.Match]:
    """Number + unit matches that are measurements ("4 foot pedals" is not)."""
    out = []
    for m in _UNIT.finditer(text):
        if m.group(2).lower() == "foot":
            nxt = _NEXT_WORD.match(text, m.end())
            if nxt and nxt.group(1).lower() in _FOOT_COMPOUNDS:
                continue
        out.append(m)
    return out


def added_numbers(text: str, notes: str) -> list[str]:
    """Numbers in the draft that are not in the notes. A number with a unit may
    also be the other-unit conversion of a notes number; a bare number may not."""
    text, sources = _norm(text), _numbers(_norm(notes))
    known = {round(v, 3) for v in sources}
    with_unit = set()
    for m in _measurements(text):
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
        matches = _measurements(sentence)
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
    warnings += unplaced_said(placed, draft.faces, notes, candidates)

    # The words that are published. ``social_text`` is not among them: no caption uses
    # it (the caption spec takes the website's own sentences), so it blocks nothing.
    words = "\n".join(
        [draft.heading, draft.place_line] + [para["text"] for para in draft.paragraphs]
    )
    for problem in unit_problems(words):
        errors.append(problem)
    extra = added_numbers(words, f"{notes}\n{facts}")
    if extra:
        errors.append(f"numbers not in the notes or facts: {', '.join(extra)}")
    names = added_names(words, allowed_text(draft, notes, facts, places))
    if names:
        errors.append(f"names not in the notes or facts: {', '.join(names)}")
    lowered = words.lower()
    brochure = [w for w in BROCHURE if w in lowered]
    if brochure:
        errors.append(f"brochure words: {', '.join(brochure)}")

    if not draft.country:
        errors.append(
            "no country: give --country, or a GeoNames gazetteer with country codes; "
            "the hashtags start with the country"
        )
    if not draft.region:
        warnings.append("no region: the hashtags will have the country and area only")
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


#: "I got a picture of it", "took a photo": a voice note saying he photographed something.
PICTURE_SAID = re.compile(
    r"\b(?:got|took|grabbed|snapped)\s+(?:a\s+|some\s+)?(?:picture|photo|pic|shot|snap)s?\b",
    re.IGNORECASE,
)
_NOTE_HEAD = re.compile(r"^Voice note (\d{1,2}):(\d{2})$")
#: the photo a "got a picture" note means: the nearest taken up to this long before the
#: note starts (he takes it, then talks), or in its first minutes
SAID_BEFORE_MIN, SAID_AFTER_MIN = 15, 2


def said_photos(notes: str, candidates) -> dict[str, str]:
    """``{photo id: his words}`` for each voice note (a ``Voice note HH:MM`` block, see
    ``transcripts.notes_text``) whose words say he took a picture: the candidate taken
    nearest before the note within :data:`SAID_BEFORE_MIN` minutes (or up to
    :data:`SAID_AFTER_MIN` after it starts). A note with no photo in that window names
    none; a time is never guessed."""
    timed = [(p.taken.hour * 60 + p.taken.minute, p.id) for p in candidates if p.taken]
    out: dict[str, str] = {}
    blocks: list[tuple[int, list[str]]] = []
    for line in notes.splitlines():
        head = _NOTE_HEAD.match(line.strip())
        if head:
            blocks.append((int(head[1]) * 60 + int(head[2]), []))
        elif blocks:
            blocks[-1][1].append(line.strip())
    for start, lines in blocks:
        said = next((x for x in lines if PICTURE_SAID.search(x)), None)
        near = [
            (t, pid) for t, pid in timed
            if start - SAID_BEFORE_MIN <= t <= start + SAID_AFTER_MIN and pid not in out
        ]  # fmt: skip
        if said and near:
            out[max(near)[1]] = said
    return out


#: "we'll have to figure out what that is", "why is it called that?": a question his
#: notes leave open, for the draft to answer from the facts (or leave out)
_ASKED = re.compile(
    r"\?|\b(?:figure out|find out|look (?:it |that |this )?up|wonder(?:ed)? (?:what|why|who|how)|no idea (?:what|why|who))\b",
    re.IGNORECASE,
)


def asked(notes: str) -> list[str]:
    """The sentences of his notes that ask something (:data:`_ASKED`), so the brief can
    list each for the draft to answer from the facts."""
    text = "\n".join(x for x in notes.splitlines() if not _NOTE_HEAD.match(x.strip()))
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        sentence = sentence.strip()
        if sentence and _ASKED.search(sentence) and sentence not in out:
            out.append(sentence)
    return out


_SHORT_NAME = re.compile(r"\b[Tt]he ((?:[A-Z][\w'’]*)(?: [A-Z][\w'’]*)*)")


def full_names(notes: str, facts: str) -> dict[str, str]:
    """``{"the Pass": "Granny's Pass"}``: a place his notes name short ("The Pass") that
    the facts name in full, one or more capitalised words before the same name. JP
    2026-12-06: places are named."""
    out: dict[str, str] = {}
    for short in dict.fromkeys(m[1] for m in _SHORT_NAME.finditer(notes)):
        full = re.search(r"((?:[A-Z][\w'’]*\s+)+)" + re.escape(short) + r"\b", facts)
        if full and not full[1].strip().lower() == "the":
            out[f"the {short}"] = f"{full[1].strip()} {short}"
    return out


def unnamed_places(text: str, notes: str, facts: str) -> list[str]:
    """The full names (:func:`full_names`) the text never uses."""
    return [full for full in full_names(notes, facts).values() if full not in text]


#: a sentence with this many words the notes and facts never use adds something he
#: did not say ("so the car waited while they passed"); it is sent back once
ADDED_SENTENCE_WORDS = 3


def added_sentences(paragraphs, notes: str, facts: str = "") -> list[tuple[str, list[str]]]:
    """``(sentence, new words)`` for each sentence with :data:`ADDED_SENTENCE_WORDS` or
    more content words (see :func:`inserted_words`) the notes and facts never use."""
    known = {_bare_word(w) for w in _words(f"{notes}\n{facts}")}
    out = []
    for para in paragraphs:
        for sentence in _sentences(para.get("text") or ""):
            new: list[str] = []
            for word in _words(sentence):
                bare = _bare_word(word)
                if (
                    bare
                    and bare not in known
                    and bare not in STOPWORDS
                    and bare not in _UNIT_WORDS
                    and not _NUMBER.fullmatch(bare)
                    and re.search(r"[^\W\d_]", bare)
                    and bare not in new
                ):
                    new.append(bare)
            if len(new) >= ADDED_SENTENCE_WORDS:
                out.append((sentence, new))
    return out


def unplaced_said(placed, faces, notes: str, candidates) -> list[str]:
    """A warning for each picture he says he took (:func:`said_photos`) that the post
    leaves out; one the model saw a face in is named as the reason."""
    out = []
    for pid, words in said_photos(notes, candidates).items():
        if pid not in placed:
            why = " (the model saw a face in it)" if pid in faces else ""
            out.append(f'you said "{words}" but {pid} is not in the post{why}')
    return out


def allowed_text(draft, notes: str, facts: str = "", places: str = "") -> str:
    """Everything a name in the draft may come from: the notes, the facts file,
    the places matched to the photos, and the (already checked) country, region
    and area lines."""
    regions = [rg.label(draft.country, r) for r in [draft.region, *draft.more_regions] if r]
    return "\n".join([notes, facts, places, draft.country, draft.area, *regions])


MAX_ALT_WORDS = 6


def alt_problems(alt: str, notes: str, facts: str, allowed: str) -> list[str]:
    """A photo description held to the text's rules: no number, name or
    brochure word the notes and facts don't have. It is a label (where the photo
    was taken, or a few plain words), never a list of what can be seen: JP
    2026-12-06, a description that itemises the photo "reads like AI"."""
    out = []
    words = alt.split()
    if len(words) > MAX_ALT_WORDS:
        out.append(f"{len(words)} words; a label is at most {MAX_ALT_WORDS}")
    if re.search(r"[,;]", alt):
        out.append("lists what the photo shows; a label names the place or one thing")
    extra = added_numbers(alt, f"{notes}\n{facts}")
    if extra:
        out.append(f"numbers not in the notes or facts: {', '.join(extra)}")
    names = added_names(alt, allowed)
    if names:
        out.append(f"names not in the notes or facts: {', '.join(names)}")
    brochure = [w for w in BROCHURE if w in alt.lower()]
    if brochure:
        out.append(f"brochure words: {', '.join(brochure)}")
    return out


_MARKER_LINE = re.compile(r"^\s*\[photo\s+\d+\]\s*$", re.IGNORECASE | re.MULTILINE)
_UNIT_WORDS = {u.lower() for u in _FAMILY} | {"°c", "°f", "c", "f", "degrees", "about"}
STOPWORDS = frozenset(
    """a an and are as at be been but by for from had has have he her his i i'd i'm i've
    in into is it it's its me my of on or our out over so than that the their them then
    there they this to too up us was we were what when where which while who will with
    you your just very also all any some not no""".split()
)


def _words(text: str) -> list[str]:
    return _norm(_MARKER_LINE.sub("", text)).replace("#", " ").split()


def word_diff(notes: str, final: str) -> list[tuple[str, str]]:
    """``(op, words)`` runs from the notes to the final text, word by word:
    op is ``=`` (kept), ``+`` (inserted) or ``-`` (removed). Words are matched
    with case and punctuation aside, then any word whose exact form changed is
    shown removed and inserted, so no edit goes unmarked."""
    a, b = _words(notes), _words(final)
    keys_a = [_bare_word(w) or w for w in a]  # case and punctuation aside
    keys_b = [_bare_word(w) or w for w in b]
    out: list[tuple[str, str]] = []
    matcher = difflib.SequenceMatcher(a=keys_a, b=keys_b, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("delete", "replace"):
            out.append(("-", " ".join(a[i1:i2])))
        if tag in ("insert", "replace"):
            out.append(("+", " ".join(b[j1:j2])))
        if tag == "equal":
            # Same word, but a changed spelling, capital or punctuation ("Inside" ->
            # "Inside,") still shows, so the review marks every change exactly.
            for i, j in zip(range(i1, i2), range(j1, j2)):
                if a[i] == b[j]:
                    _extend(out, "=", b[j])
                else:
                    _extend(out, "-", a[i])
                    out.append(("+", b[j]))
    return out


def _extend(out: list[tuple[str, str]], op: str, word: str) -> None:
    if out and out[-1][0] == op:
        out[-1] = (op, f"{out[-1][1]} {word}")
    else:
        out.append((op, word))


def _bare_word(word: str) -> str:
    return re.sub(r"^[^\w°]+|[^\w°]+$", "", word.lower()).removesuffix("'s")


def inserted_words(notes: str, final: str, facts: str = "") -> list[str]:
    """Content words the final text has that the notes (or facts) never use:
    not stopwords, units, numbers or punctuation, so an added claim shows."""
    known = {_bare_word(w) for w in _words(f"{notes}\n{facts}")}
    out: list[str] = []
    for op, run in word_diff(notes, final):
        if op != "+":
            continue
        for word in run.split():
            bare = _bare_word(word)
            if (
                not bare
                or bare in known
                or bare in STOPWORDS
                or bare in _UNIT_WORDS
                or _NUMBER.fullmatch(bare)
                or not re.search(r"[^\W\d_]", bare)
                or bare in out
            ):
                continue
            out.append(bare)
    return out


def caption_problems(
    caption: str, place_line: str, country: str, after_tags: str = "", max_chars: int = 0
) -> list[str]:
    """The caption spec's layout: the place first, both units, the country tag first,
    and the hashtags last, or followed only by ``after_tags`` (Instagram's
    ``Full story at the link in our bio.``); with ``max_chars``, at most that long."""
    out = []
    if max_chars and len(caption) > max_chars:
        out.append(f"{len(caption)} characters, over the {max_chars} allowed")
    if not caption.startswith(place_line):
        out.append("caption must start with the place")
    out += unit_problems(caption)
    tags = re.findall(r"#\w+", caption)
    first = rg.tag(country)
    if not first or not tags or tags[0] != first:
        out.append(f"hashtags must start with the country tag {first or '(no country)'}")
    lines = [line for line in caption.rstrip().split("\n") if line.strip()]
    if after_tags:
        if not lines or lines[-1] != after_tags:
            out.append(f"the caption must end with {after_tags!r}")
        elif len(lines) < 2 or not lines[-2].startswith("#"):
            out.append(f"hashtags must come just before {after_tags!r}")
    elif not lines or not lines[-1].startswith("#"):
        out.append("hashtags must come last")
    return out
