"""A reel's title and the first line of its words name what it shows, not only where.

Owner, 2026-12-06: a cow reel went out on YouTube titled "County Donegal" ("a horrible
title"); the feature should be the title or description of every reel. The journal day's
caption opened with its place line, and a day whose notes named no place got the county
alone as that line (``journal_day.build._fill_place``); the reel's YouTube title is the
caption's first line (``publishing.day_reels.youtube_title``), so the title was the county.
A drive Short could be titled with its measured place and nothing else
(``social_generator._fact_title``), and an Instagram opener was the pin and the place.

Every reel and Short title, and the first line of every reel's description or caption, on
YouTube, Facebook and Instagram, goes through :func:`lead_problem`:

- hashtags, links, "GoMoveShift", every place word (the places the post itself names, a
  ``County X`` / ``X County`` / ``Co. X`` form, a region or country the journal's own
  region table knows, a bare country ``content_gates`` refuses), grammar words and numbers
  are taken out;
- what is left must hold a word: the thing the reel shows (a waterfall, a trail, a beach,
  the cows). A title that is only a place ("County Donegal", "Donegal, Ireland") is refused.

The check is pure (no network, no files), so it runs at plan time (the journal day's build
before the Approve, ``day_reels.parse_request`` when a reel is handed over, the Short title
builder) and again at upload (the queue drain's hold, the media bridge's Facebook,
Instagram and YouTube consumers), where a refused reel is held with the reason and an
alert, never posted. ``tests/test_reel_title_gate.py`` holds every reel title builder and
upload client to it.

The feature a lead names comes from, first match wins (:func:`choose_feature`): the
owner's notes, a named feature the footage's own GPS is within
:data:`GPS_FEATURE_RADIUS_KM` of (the shared place resolver, ``gomoveshift.places``), the
scene description the model wrote before the Approve. Nothing is invented: with none of
the three the reel is held, saying so.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable, Iterable, Optional, Sequence

#: Incident kind the queue drain writes for a reel held for its title or caption lead.
REEL_TITLE_HOLD_KIND = "delivery_reel_title_hold"
#: Incident kind for a reel refused at enqueue (``enqueue_from_plan``) for the same reason.
REEL_TITLE_REFUSED_KIND = "reel_title_refused"

#: Where a feature for a lead may come from, in the order :func:`choose_feature` takes them.
FEATURE_SOURCES = ("notes", "gps", "scene")

#: How far (km) a named feature may lie from the footage's own GPS to be the reel's
#: feature: seen from where the camera stood, not somewhere on the same map sheet.
GPS_FEATURE_RADIUS_KM = 0.5

#: The longest scene description kept as a lead's feature (cut at a word).
SCENE_FEATURE_MAX_CHARS = 60

#: Resolver kinds that name where a camera is, not what it shows.
_NOT_A_FEATURE_KINDS = frozenset({"town", "county", "state", "country", "admin"})

#: Grammar words: no feature by themselves. Not a place or feature list.
_FUNCTION_WORDS = frozenset(
    "a an the and or but nor of in on at to from by for with into onto over under near "
    "along through via around across up down out off past beside between above below "
    "behind beyond toward towards is are was were be been being it its this that these "
    "those our my his her their your we i you he she they as than then there here".split()
)
#: A Short's date stamp ("Sep 19, 5th stretch: ..."), its length ("38 seconds") and its
#: weekday say when, not what: no feature by themselves.
_STAMP_WORDS = frozenset(
    "jan feb mar apr may jun jul aug sep sept oct nov dec january february march april june "
    "july august september october november december monday tuesday wednesday thursday "
    "friday saturday sunday stretch stretches second seconds".split()
)
#: Words of an administrative area's name ("County Cork", "Clare County", "Co. Kerry").
_ADMIN_WORDS = frozenset({"county", "co", "state", "province", "parish", "region", "district"})

_HASHTAG_RE = re.compile(r"#[^\s#]+")
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_BRAND_RE = re.compile(r"\bgo\s*move\s*shift\b", re.IGNORECASE)
_IN_4K_RE = re.compile(r"\bin\s+4k\b", re.IGNORECASE)
#: ``County Donegal`` / ``Co. Donegal`` / ``Co Donegal``: the word after is a place.
_COUNTY_BEFORE_RE = re.compile(r"\b(?:County|COUNTY|Co\.?)\s+([A-Z][\w'’-]*)")
#: ``Wythe County`` / ``St. Mary's County``: the word before is a place.
_COUNTY_AFTER_RE = re.compile(r"(?:\b(?:St|Saint)\.?\s+)?\b([A-Z][\w'’-]*)\s+(?:County|COUNTY)\b")
_WORD_RE = re.compile(r"[^\W_]+(?:['’][^\W_]+)*")
_PART_SPLIT_RE = re.compile(r",|\(|\)|\s+(?:and|to|&)\s+", re.IGNORECASE)


def _fold(text: str) -> str:
    """Accents off, case folded, spaces collapsed: how place words are compared."""
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    bare = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(bare.replace("’", "'").casefold().split())


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(_fold(text))


@lru_cache(maxsize=1)
def _known_places() -> tuple[frozenset[str], frozenset[str]]:
    """``(any_case, capitalised_only)`` place phrases the code already holds: the journal's
    region table (its fixed region names with their prefix, its country names) and the bare
    countries ``content_gates`` refuses. A region name such as ``Down`` or ``Clare`` is a
    place only where the text capitalises it."""
    from .journal_day import regions as rg
    from .pipeline.validation.content_gates import _BARE_COUNTRY_NAMES

    any_case = {_fold(n) for n in _BARE_COUNTRY_NAMES}
    any_case |= {_fold(n) for n in rg.COUNTRIES.values()}
    any_case |= {_fold(n) for n in rg.STYLES}
    capitalised: set[str] = set()
    for style in rg.STYLES.values():
        for region in style.regions:
            capitalised.add(region)
            if style.prefix:
                any_case.add(_fold(f"{style.prefix}{region}"))
    return frozenset(any_case), frozenset(capitalised)


def _place_phrases(places: Iterable[str]) -> set[str]:
    """Every place a post names, whole and in parts: ``"Colleton County, SC"`` gives
    ``colleton county, sc``, ``colleton county``, ``colleton`` and ``sc``."""
    out: set[str] = set()
    for place in places or ():
        text = " ".join(str(place or "").split())
        if not text:
            continue
        out.add(_fold(text))
        for part in _PART_SPLIT_RE.split(text):
            part = part.strip(" .,;:-")
            if not part:
                continue
            out.add(_fold(part))
            for m in _COUNTY_BEFORE_RE.finditer(part):
                out.add(_fold(m.group(1)))
            for m in _COUNTY_AFTER_RE.finditer(part):
                out.add(_fold(m.group(1)))
            stripped = re.sub(r"^(?:county|co\.?)\s+|\s+county$", "", part, flags=re.IGNORECASE)
            if stripped.strip():
                out.add(_fold(stripped))
    out.discard("")
    return out


def _cut_phrases(text: str, phrases: Iterable[str], *, ignore_case: bool) -> str:
    for phrase in sorted(set(phrases), key=len, reverse=True):
        if not phrase:
            continue
        pattern = r"(?<![\w'])" + r"\s+".join(map(re.escape, phrase.split())) + r"(?![\w'])"
        text = re.sub(pattern, " | ", text, flags=re.IGNORECASE if ignore_case else 0)
    return text


def _analyse(text: str, places: Iterable[str] = ()) -> tuple[list[str], bool]:
    """``(content words, a place was named)`` for ``text`` (:func:`content_words`)."""
    raw = unicodedata.normalize("NFC", str(text or ""))
    raw = _URL_RE.sub(" ", raw)
    raw = _HASHTAG_RE.sub(" ", raw)
    raw = _BRAND_RE.sub(" ", raw)
    raw = _IN_4K_RE.sub(" ", raw)
    raw, before = _COUNTY_BEFORE_RE.subn(" | ", raw)
    raw, after = _COUNTY_AFTER_RE.subn(" | ", raw)
    named = bool(before or after)
    folded = _fold(raw)
    any_case, capitalised = _known_places()
    cut = _cut_phrases(folded, _place_phrases(places) | any_case, ignore_case=True)
    named = named or cut != folded
    # Capitalised-only region names are matched on the original casing.
    kept = [w for w in _WORD_RE.findall(raw) if w not in capitalised]
    named = named or len(kept) != len(_WORD_RE.findall(raw))
    keep_folded = set(_words(" ".join(kept)))
    out = []
    for word in _WORD_RE.findall(cut):
        if word not in keep_folded:
            continue
        if word in _FUNCTION_WORDS or word in _ADMIN_WORDS or word in _STAMP_WORDS:
            continue
        if word.isdigit() or len(word) <= 2 or re.fullmatch(r"\d+(?:st|nd|rd|th)", word):
            continue
        out.append(word)
    return out, named


def content_words(text: str, places: Iterable[str] = ()) -> list[str]:
    """The words of ``text`` that are not a place, the brand, a hashtag, a link, a grammar
    word or a number: what the title says the reel shows."""
    return _analyse(text, places)[0]


def lead_problem(text: str, places: Iterable[str] = (), *, where: str = "title") -> Optional[str]:
    """Why ``text`` may not be a reel's ``where`` (its title, or the first line of its
    description or caption), ``None`` when it may: a lead that names a place must name
    something beyond it ("County Donegal", "Donegal, Ireland" and "Ireland in 4K" are
    refused; a lead naming no place at all is not this check's to judge).

    ``places`` are the places the post itself names (its place line, the clip's counties,
    the request's place, the country); the journal's region table and the bare countries
    count without being passed."""
    shown = " ".join(str(text or "").split())
    words, named = _analyse(shown, places)
    if words or not named:
        return None
    return (
        f"the reel's {where} {shown!r} names only a place, not what the reel shows; "
        "lead with the feature (the waterfall, trail, beach, cliff, landmark or animals) "
        "beside the place, from the notes, the clip's GPS or the scene description"
    )


def caption_lead(caption: str) -> str:
    """The first line of words a caption opens with (hashtag-only lines skipped)."""
    for line in str(caption or "").splitlines():
        if _HASHTAG_RE.sub("", line).strip():
            return line.strip()
    return ""


def caption_lead_problem(
    caption: str, places: Iterable[str] = (), *, where: str = "caption's first line"
) -> Optional[str]:
    """:func:`lead_problem` on the first line of ``caption``."""
    return lead_problem(caption_lead(caption), places, where=where)


def post_problem(
    *,
    title: Optional[str] = None,
    captions: Sequence[tuple[str, Optional[str]]] = (),
    places: Iterable[str] = (),
) -> Optional[str]:
    """The first refusal for a reel's YouTube ``title`` and each ``(platform, caption)``
    first line, ``None`` when every one names what the reel shows."""
    places = list(places or ())
    if title is not None:
        problem = lead_problem(title, places, where="YouTube title")
        if problem:
            return problem
    for platform, caption in captions:
        if caption is None:
            continue
        problem = caption_lead_problem(caption, places, where=f"{platform} first line")
        if problem:
            return problem
    return None


# --- the feature a lead names ---------------------------------------------------------


@dataclass(frozen=True)
class Feature:
    """What a reel shows, for its lead: the words and where they came from
    (:data:`FEATURE_SOURCES`), and ``detail`` (a GPS feature's distance and kind)."""

    text: str
    source: str
    detail: str = ""


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split()).strip(" .,;:-—")


def _scene_clause(text: str) -> str:
    """The scene description's first clause, at most :data:`SCENE_FEATURE_MAX_CHARS`."""
    first = re.split(r"[.;:!?\n]", _clean(text), maxsplit=1)[0].strip()
    if len(first) > SCENE_FEATURE_MAX_CHARS:
        first = first[:SCENE_FEATURE_MAX_CHARS].rsplit(" ", 1)[0]
    words = first.strip(" ,;:-").split()
    while words and _fold(words[-1]) in _FUNCTION_WORDS:
        words.pop()  # never end on "beside a"
    first = " ".join(words).strip(" ,;:-")
    return first[:1].upper() + first[1:] if first else ""


def _attr(item: Any, name: str) -> Any:
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def gps_feature(
    features: Iterable[Any], places: Iterable[str] = (), radius_km: float = GPS_FEATURE_RADIUS_KM
) -> Optional[Feature]:
    """The nearest named feature (``gomoveshift.places.NamedFeature`` or a dict with
    ``name``, ``kind``, ``distance_km``) within ``radius_km`` of the footage, ``None`` when
    there is none. A feature with no measured distance is never taken."""
    best = None
    for item in features or ():
        name, kind, km = (
            _clean(_attr(item, "name")),
            _attr(item, "kind"),
            _attr(item, "distance_km"),
        )
        if not name or str(kind or "") in _NOT_A_FEATURE_KINDS:
            continue
        try:
            km = float(km)
        except (TypeError, ValueError):
            continue
        if km < 0 or km > radius_km or lead_problem(name, places) is not None:
            continue
        if best is None or km < best[0]:
            best = (km, name, str(kind or "feature"))
    if best is None:
        return None
    km, name, kind = best
    return Feature(name, "gps", f"{kind} {km:.2f} km from the footage")


def choose_feature(
    *,
    notes: Iterable[str] = (),
    gps: Iterable[Any] = (),
    scene: Iterable[str] = (),
    places: Iterable[str] = (),
    radius_km: float = GPS_FEATURE_RADIUS_KM,
) -> Optional[Feature]:
    """The feature a reel's lead names: the owner's ``notes`` first, then a ``gps``
    feature within ``radius_km`` of the footage, then the model's ``scene`` description
    (written before the Approve). Each must name something beyond the place. ``None``
    when none does: the caller holds the reel, it never invents one."""
    places = list(places or ())
    for text in notes or ():
        text = _clean(text)
        if text and lead_problem(text, places) is None:
            return Feature(text, "notes")
    found = gps_feature(gps, places, radius_km)
    if found is not None:
        return found
    for text in scene or ():
        clause = _scene_clause(text)
        if clause and lead_problem(clause, places) is None:
            return Feature(clause, "scene")
    return None


def gps_features(points: Sequence[Any], features_fn: Optional[Callable[..., list]] = None) -> list:
    """Named features near ``points`` from the shared place resolver
    (``gomoveshift.places.nearby_features``), or ``features_fn`` when given. ``[]`` with no
    points, or while the resolver is not installed in this build."""
    if not points:
        return []
    if features_fn is None:
        try:
            from .places import nearby_features as features_fn  # type: ignore[no-redef]
        except ImportError:
            return []
    return list(features_fn(points) or [])


def notes_name(feature: str, notes: str) -> bool:
    """True when every word ``feature`` holds beyond its places and grammar is in
    ``notes`` (a plural ``s`` either way): a feature the model read from the owner's notes
    and did not add."""
    said = set(_words(notes))
    said |= {w[:-1] for w in said if w.endswith("s")}
    words = [w for w in _words(feature) if w not in _FUNCTION_WORDS and not w.isdigit()]
    return bool(words) and all(w in said or w.rstrip("s") in said for w in words)


def feature_lead(feature: str, place: str) -> str:
    """``"<feature>, <place>"``; the feature alone when it already names the place."""
    feature, place = _clean(feature), _clean(place)
    if not place or _fold(place) in _fold(feature):
        return feature
    if not feature:
        return place
    return f"{feature}, {place}"


# --- a queued post ----------------------------------------------------------------------


def _get(obj: Any, *names: str) -> Any:
    for name in names:
        if obj is None:
            return None
        obj = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
    return obj


def is_reel(record: Any) -> bool:
    """True for a reel or Short: format ``short``, or no format stated and vertical (or
    square) media of at most three minutes (a day reel's asset sidecar states none). A
    long-form, a photo and a carousel are not reels."""
    fmt = _get(record, "format")
    if fmt is not None:
        return fmt == "short"
    media = _get(record, "media")
    try:
        width, height = int(_get(media, "width")), int(_get(media, "height"))
        seconds = float(_get(media, "duration_seconds"))
    except (TypeError, ValueError):
        return False
    return 0 < width <= height and 0 < seconds <= 180


def record_places(record: Any) -> list[str]:
    """The places a queued post names for itself: its sampled regions, its bracket route's
    label and the towns and counties its clip's route record measured."""
    out = [str(r) for r in (_get(record, "sampled_regions") or ()) if r]
    label = _get(record, "bracket_route", "label")
    if label:
        out.append(str(label))
    route = _get(record, "route_record") or {}
    if isinstance(route, dict):
        for item in [*(route.get("places") or ()), *(route.get("bins") or ())]:
            if isinstance(item, dict):
                out += [str(item[k]) for k in ("name", "town", "county") if item.get(k)]
    return out


#: The texts each platform's row posts. A row is judged on its own texts only: another
#: platform's post may already be live, and its text can no longer change (2026-12-07:
#: Instagram row 313 was held at its slot for a YouTube title live since Dec 2).
_PLATFORM_TEXTS = {
    "youtube": ("YouTube title", "YouTube description"),
    "facebook": ("Facebook",),
    "instagram": ("Instagram",),
}


def record_problem(record: Any, platform: Optional[str] = None) -> Optional[str]:
    """Why a queued reel (a ``PublishRecord`` or its sidecar dict) may not publish: its
    YouTube title, or the first line of its YouTube description, Facebook description or
    Instagram caption, names only a place. ``None`` for a post that is not a reel.

    ``platform`` (a delivery row's) judges only the texts that platform posts
    (:data:`_PLATFORM_TEXTS`); without it, or for a platform not listed there, every
    text is judged, as at enqueue."""
    if not is_reel(record):
        return None
    wanted = _PLATFORM_TEXTS.get(str(platform or "").lower())
    payloads = _get(record, "payloads")
    youtube = _get(payloads, "youtube")
    title = _get(youtube, "title")
    captions = [
        ("YouTube description", _get(youtube, "description")),
        ("Facebook", _get(payloads, "facebook", "description")),
        ("Instagram", _get(payloads, "instagram", "caption")),
    ]
    if wanted is not None:
        title = title if "YouTube title" in wanted else None
        captions = [(p, c) for p, c in captions if p in wanted]
    return post_problem(
        title=title,
        captions=[(p, c) for p, c in captions if isinstance(c, str)],
        places=record_places(record),
    )


def record_hold_incident(platform: str, key: str, reason: str) -> None:
    """One open :data:`REEL_TITLE_HOLD_KIND` health incident for a reel an upload client
    held for its lead (``health check`` pushes its ``detail``), deduped on ``key`` while
    the reason stands. A failed write never posts the reel: it only goes unsaid."""
    import logging

    from .health.store import (
        default_data_root,
        default_incidents_dir,
        load_all,
        new_incident,
        safe_name,
        utc_iso,
        write_row,
    )

    ident = f"{REEL_TITLE_HOLD_KIND}:{platform}:{key}"
    try:
        incidents_dir = default_incidents_dir(default_data_root())
        rows, _bad = load_all(incidents_dir)
        prior = next((r for r in rows if r.get("key") == ident and not r.get("resolved_at")), None)
        if prior is not None and prior.get("reason") == reason:
            return
        now = utc_iso()
        write_row(
            incidents_dir,
            new_incident(
                REEL_TITLE_HOLD_KIND,
                ident,
                f"{REEL_TITLE_HOLD_KIND}_{safe_name(platform)}_{safe_name(key)}.json",
                prior["detected_at"] if prior else now,
                platform=platform,
                reason=reason,
                detail=f"A {platform} reel was held, nothing posted: {reason}.",
            ),
        )
    except OSError as exc:
        logging.getLogger(__name__).warning(
            "could not record the reel title hold %s: %s", ident, exc
        )
