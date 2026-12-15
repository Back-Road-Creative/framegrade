"""Orchestration: photos folder + notes -> ``<out>/`` with everything for one day.

``<out>/<YYYY-MM-DD> post picks/``  01.jpg... and post.txt (what "Load from Drive" reads)
``<out>/instagram/``         the same photos, portrait ones cropped to 4:3
``<out>/captions.json``      Facebook caption + first comment, Instagram caption
``<out>/review.html``        every photo, its scores, what was kept and why
``<out>/preview.html``       the journal entry and the photo posts as they will look,
                             in one self-contained file (photos embedded)
``<out>/run.json``           the same as data, the checks, and the AI cost
``<out>/picks.json``         every photo by sha256: picked or not, and the rule why
``<out>/gps.json``           every photo's GPS and its source (GPX track, voice note,
                             exif, map pin, none)
``<out>/walks.json``         the walks in the day's GPX track, each in one sentence
``<out>/enhanced/``          every photo developed (``enhance``) before it was scored:
                             what was measured, picked, published and put in the reel
``<out>/reel-plan.json``     only with reel stills: the photo reel, fixed before the
                             Approve, beside ``reel-stills/NN.png`` (what renders it)
``<out>/day-reel-request.json``  only with a reel video id (always FB + IG + YouTube;
                                 it posts ~3 h after the photo post, at a slot)

With a used-media ledger, photos already used anywhere are left out. The day's
picks are recorded in it (``journal:<trip>/day-N``) only once ``--apply`` has
saved the day (:func:`record_used`); a dry run records nothing, and saving the
same day again replaces its rows.

Nothing here knows a country: the country, region and hashtags come from
``regions`` (``--country``/``--region``, the gazetteer or the notes), and the
day link from the journey slug and day number.

When a check fails only ``review.html``, ``preview.html`` and ``run.json`` are written.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from PIL import Image

from .. import spend
from ..instagram_hashtags import (
    INSTAGRAM_MAX_HASHTAGS,
    assert_instagram_hashtags_within_cap,
    cap_instagram_hashtags,
)
from ..publishing.reel_quote import shown_text
from . import ai, checks, places
from . import enhance as en
from . import gps as gp
from . import photos as ph
from . import preview as pv
from . import regions as rg
from . import research as rs
from . import track as tk
from . import used_media as um
from . import walks as wk
from .day_date import day_date_label, without_day_number

PUBLISH_DIM = 2048
REEL_SCHEMA = "gms.day_reel_request/v1"
PICKS_NAME = "picks.json"
PICKS_SCHEMA = "gms.day_picks/v1"
REEL_STILLS_DIR = "reel-stills"
#: ``pipeline.photos.reel_plan.PLAN_NAME``, repeated so a day without a reel never
#: imports the video pipeline.
REEL_PLAN_NAME = "reel-plan.json"
WALKS_NAME = "walks.json"
WALKS_SCHEMA = "gms.day_walks/v1"
SITE = "https://gomoveshift.com"
REVIEW_PAGE = "review.html"
RESEARCH_NAME = "research-facts.md"
PREVIEW_PAGE = pv.PREVIEW_PAGE


@dataclass
class Result:
    out: Path
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    picks: Path | None = None
    draft: ai.Draft | None = None
    # The exported photos in number order: recorded in the ledger after --apply.
    picked: list = field(default_factory=list)
    # Why the place line, region, country or area changed (also in run.json).
    place_notes: list[str] = field(default_factory=list)
    # The walks in the day's GPX track (``walks.Walk``), with their sentences.
    walks: list = field(default_factory=list)
    # "draft: kept from previous run", "draft: kept, N sentence(s) rewritten" or
    # "draft: written fresh" (empty when no draft was made).
    draft_status: str = ""
    # The day's merged GPX track (``track.Track``) and time zone, for the route reel.
    track: object = None
    zone: object = None


def journal_url(trip: str, day: int) -> str:
    return f"{SITE}/journeys/{trip}/#day-{day}"


def journal_use(trip: str, day: int) -> str:
    """The used-media ledger's name for this day's picks."""
    return f"journal:{trip}/day-{day}"


def hashtags(country: str, regions=(), area: str = "") -> str:
    """``#<Country> #<Area> #<Region>...``: see ``regions.hashtags``."""
    return " ".join(rg.hashtags(country, regions, area))


#: The most hashtags the site keeps in ``place.hashtags`` and Facebook's caption carries.
PLACE_MAX_TAGS = 8


def place_payload(draft: ai.Draft) -> dict:
    """The ``place`` object the site's day save takes: only non-empty fields.
    ``hashtags`` is in the caption spec's order (country, area, regions), so its first
    five are Instagram's."""
    tags = rg.hashtags(draft.country, [draft.region, *draft.more_regions], draft.area)
    place = {
        "line": draft.place_line[:200],
        "country": draft.country[:60],
        "region": draft.region[:60],
        "area": draft.area[:60],
        "hashtags": [t for t in tags if re.fullmatch(r"#[A-Za-z0-9]{1,40}", t)][:PLACE_MAX_TAGS],
    }
    return {k: v for k, v in place.items() if v}


def instagram_hashtags(country: str, regions=(), area: str = "") -> str:
    """:func:`hashtags` within Instagram's cap (``INSTAGRAM_MAX_HASHTAGS``): the first
    five in their stored order (country, area, then the regions in order)."""
    return " ".join(cap_instagram_hashtags(rg.hashtags(country, regions, area)))


# ---- The caption spec --------------------------------------------------------------
# One shape for the PC path and the phone app: svc-media-bridge docs/caption-spec.md,
# whose golden cases (tests/fixtures/caption_spec.json) both repos run. The section
# numbers below are that document's.

#: Instagram's last line (section 4): no link works in an Instagram caption.
INSTAGRAM_BIO_LINE = "Full story at the link in our bio."
#: Instagram's caption limit, in characters (code points).
INSTAGRAM_CAPTION_MAX = 2200
#: A first sentence shorter than this may take the second one too (section 2, rule 5) ...
LEAD_ONE_MAX = 120
#: ... when both together are at most this; a longer first sentence is cut (rule 4).
LEAD_MAX = 300
#: A photo's place label longer than this is left out of the route (section 5).
ROUTE_LABEL_MAX = 60
ROUTE_JOIN = " · "
ELLIPSIS = "…"

_PHOTO_MARK = re.compile(r"\[photo[^\]]*\]", re.IGNORECASE)
_PIECE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_ENDS_SENTENCE = re.compile(r"[.!?…][\"'’”)\]]*$")
_WELL_FORMED_TAG = re.compile(r"#\w{1,60}", re.ASCII)
# A hashtag as Instagram links one (the app's phoneInstagramCaption_ / phoneCommentOk_).
_LINKED_TAG = re.compile(r"(^|[^\w&/#])(#\w*[^\W\d_]\w*)", re.ASCII)
_LINK = re.compile(r"https?:|www\.|://", re.IGNORECASE)


def _clean(text) -> str:
    """Every run of white space as one space, trimmed (the spec's ``clean``)."""
    return re.sub(r"\s+", " ", str(text or "")).strip()


def site_name(origin: str = SITE) -> str:
    """The origin's host, lower case, without its scheme, a leading ``www.`` or any path."""
    host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", (origin or "").strip(), flags=re.IGNORECASE)
    host = host.split("/", 1)[0].lower()
    return host[4:] if host.startswith("www.") else host


def lead_sentences(text: str) -> str:
    """The day's own first one or two sentences of the website text (section 2): piece
    1, plus piece 2 when piece 1 is under :data:`LEAD_ONE_MAX` characters and both with
    their joiner are at most :data:`LEAD_MAX`. Never cut, except a piece 1 over
    :data:`LEAD_MAX`: its longest run of whole words that fits with ``…``. "" with no text."""
    pieces = [
        p for p in (_clean(x) for x in _PIECE_SPLIT.split(_PHOTO_MARK.sub("", text or ""))) if p
    ]
    if not pieces:
        return ""
    first = pieces[0]
    if len(first) > LEAD_MAX:
        words = first.split(" ")
        if len(words[0]) + len(ELLIPSIS) > LEAD_MAX:
            return first[: LEAD_MAX - len(ELLIPSIS)] + ELLIPSIS
        run = words[0]
        for word in words[1:]:
            if len(run) + 1 + len(word) + len(ELLIPSIS) > LEAD_MAX:
                break
            run = f"{run} {word}"
        return run.rstrip().rstrip(" ,;:–—-").rstrip() + ELLIPSIS
    if len(pieces) > 1 and len(first) < LEAD_ONE_MAX:
        if len(first) + 1 + len(pieces[1]) <= LEAD_MAX:
            joiner = " " if _ENDS_SENTENCE.search(first) else "\n"
            return f"{first}{joiner}{pieces[1]}"
    return first


def route_line(places) -> str:
    """The route (section 5): the photos' place labels in photo order, ``clean``ed; a label
    that is empty, over :data:`ROUTE_LABEL_MAX` characters or carries a link or a hashtag
    is left out, a repeat (any case) too; joined by `` · ``."""
    seen: list[str] = []
    for label in places or ():
        label = _clean(label)
        if not label or len(label) > ROUTE_LABEL_MAX:
            continue
        if _LINK.search(label) or _LINKED_TAG.search(label):
            continue
        if label.lower() not in {s.lower() for s in seen}:
            seen.append(label)
    return ROUTE_JOIN.join(seen)


def _instagram_closing(text: str) -> str:
    """The app's ``phoneIgCaption_``: the first five hashtags in the text kept (one in
    the summary takes one of the five), the rest dropped, then the bio line last."""
    kept = 0

    def keep(match: "re.Match[str]") -> str:
        nonlocal kept
        kept += 1
        return match.group(0) if kept <= INSTAGRAM_MAX_HASHTAGS else match.group(1)

    caption = _LINKED_TAG.sub(keep, text)
    caption = re.sub(r"[ \t]{2,}", " ", re.sub(r"[ \t]+\n", "\n", caption)).strip()
    if not caption.endswith(INSTAGRAM_BIO_LINE):
        caption = f"{caption}\n\n{INSTAGRAM_BIO_LINE}" if caption else INSTAGRAM_BIO_LINE
    assert_instagram_hashtags_within_cap(caption, where="journal-day caption")
    return caption


def caption_spec(
    heading: str,
    place_line: str,
    text: str,
    tags,
    date_label: str = "",
    photo_places=(),
    origin: str = SITE,
) -> dict:
    """The day's suggested words for both networks, from what the site holds for the
    day: ``{facebook, instagram, fbComment, igComment}`` (the app view's field names).

    First line: the place line, else the heading. Then :func:`lead_sentences`.
    Facebook: ``Full story: <site> (Journeys)`` and up to :data:`PLACE_MAX_TAGS`
    well-formed hashtags in stored order. Instagram: the first five of them, then
    ``Full story at the link in our bio.`` last. First comment, both networks: the
    route (:func:`route_line`) with two or more labels, else the date "in full"
    with no link. Instagram's 2200 characters are checked by the caller
    (:func:`checks.caption_problems`), never cut here."""
    first = _clean(place_line) or _clean(heading)
    lead = lead_sentences(text)
    good = [t for t in (tags or ()) if isinstance(t, str) and _WELL_FORMED_TAG.fullmatch(t)]
    stored = good[:PLACE_MAX_TAGS]
    site = site_name(origin)

    def join(*blocks: str) -> str:
        return "\n\n".join(b for b in blocks if b)

    facebook = join(first, lead, f"Full story: {site} (Journeys)", " ".join(stored))
    instagram = _instagram_closing(join(first, lead, " ".join(cap_instagram_hashtags(stored))))
    route = route_line(photo_places)
    if ROUTE_JOIN in route:
        fb_comment = ig_comment = route
    else:
        # A day with no date at all (the PC path only) says "In full" alone.
        when = f"{date_label} in full" if date_label else "In full"
        fb_comment = f"{when} on {site} (Journeys)"
        ig_comment = f"{when}: link in our bio."
    return {
        "facebook": facebook,
        "instagram": instagram,
        "fbComment": fb_comment,
        "igComment": ig_comment,
    }


def caption_spec_case(day: dict) -> dict:
    """:func:`caption_spec` from the golden cases' input shape (``heading``, ``text``,
    ``place {line, hashtags}``, ``photos [{place}]``, ``start``, ``n``, ``origin``); an
    empty or missing ``start`` means no date."""
    place = day.get("place") or {}
    # No ``start`` (a day with no date at all): the comments say "In full" alone.
    start = day.get("start") or ""
    when = date.fromisoformat(start) + timedelta(days=int(day["n"]) - 1) if start else None
    return caption_spec(
        day.get("heading", ""),
        place.get("line", ""),
        day.get("text", ""),
        place.get("hashtags") or [],
        day_date_label(when),
        [(p or {}).get("place", "") for p in day.get("photos") or []],
        day.get("origin") or SITE,
    )


def captions(
    draft: ai.Draft,
    trip: str,
    day: int,
    numbering: dict | None = None,
    when=None,
    photo_places=(),
    walks=(),
) -> dict:
    """The day's two captions and first comments, by the caption spec
    (:func:`caption_spec`), from the website's own words: never ``social_text``.
    ``when`` is the day's date (a date, datetime or ``YYYY-MM-DD``): the first comment
    names it, never "Day N" (owner, 2026-12-08). ``photo_places``: each published
    photo's place label, in photo order."""
    spec = caption_spec(
        draft.heading,
        draft.place_line,
        website_text(draft, walks),
        place_payload(draft).get("hashtags", []),
        day_date_label(when),
        photo_places,
    )
    alts = {
        f"{n:02d}.jpg": draft.alts[pid]
        for pid, n in (numbering or {}).items()
        if draft.alts.get(pid)
    }
    return {
        "facebook": {"caption": spec["facebook"], "first_comment": spec["fbComment"]},
        "instagram": {"caption": spec["instagram"], "first_comment": spec["igComment"]},
        "journal_url": journal_url(trip, day),
        "place": place_payload(draft),
        "alts": alts,
    }


def _research(result, notes, measured, note_places, runner, use, provider="claude"):
    """Research the day before the draft: ``(facts, run.json record)``. A failure is a
    warning and no facts; it never blocks the run."""
    points = [p.gps for p in measured if p.gps]
    names = [pl.name for pl in note_places]
    try:
        with spend.run_scope(use):
            facts = rs.research(
                notes,
                points,
                names,
                provider=provider,
                warnings=result.warnings,
                **({"run": runner} if runner else {}),
            )
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        result.warnings.append(f"research skipped: {exc}")
        return [], {"facts": [], "error": str(exc)}
    (result.out / RESEARCH_NAME).write_text(rs.markdown(facts), encoding="utf-8")
    return facts, {"facts": [f.as_dict() for f in facts], "error": ""}


def _placed_points(draft: ai.Draft, candidates) -> list:
    by_id = {p.id: p for p in candidates}
    placed = [by_id[pid] for para in draft.paragraphs for pid in para["photos"] if pid in by_id]
    return [p.gps for p in placed if p.gps]


def _fill_place(
    draft: ai.Draft, candidates, gazetteer: Path | None, hints: dict, county_only: bool = False
) -> tuple[list[str], list[str]]:
    """Settle the country and region, and fill a missing place line.

    The country is ``--country``, else the gazetteer's country for the placed
    photos' GPS (or the one most of its rows are in), else the model's reading
    of the notes. The region is ``--region``, else the model's (when it is a
    region of that country), else the region most placed photos were taken in;
    any others go in the hashtags too. A day with no place line (a recap day)
    gets the region line, or just the country. Returns (notes, errors); every
    note is a warning, so the review page shows where each fill came from.

    The journey's base county (``hints["base_region"]``, ``site.journey_base_region``)
    fills a region nothing else gave. With ``county_only`` (the notes name no place and
    no photo has GPS) nothing is guessed: the region is ``--region`` or that base
    county, and the place line is its region line unless ``--place`` gave one.
    """
    notes: list[str] = []
    errors: list[str] = []
    points = _placed_points(draft, candidates) or [p.gps for p in candidates if p.gps]

    given = (hints.get("country") or "").strip()
    from_gaz = places.country_by_gps(gazetteer, points) if gazetteer else ""
    country = given or from_gaz or draft.country
    if not given and from_gaz and draft.country and draft.country != from_gaz:
        notes.append(f"country from the gazetteer: {from_gaz!r}, not {draft.country!r}")
    elif not given and from_gaz and not draft.country:
        notes.append(f"country from the gazetteer: {from_gaz}")
    draft.country = country

    admin = places.admin_names(gazetteer, country) if gazetteer and country else set()
    hinted = (hints.get("region") or hints.get("county") or "").strip()
    base = rg.bare(country, (hints.get("base_region") or "").strip())
    if base and rg.valid_region(country, base, admin):
        notes.append(f"the journey's base county left out: {rg.valid_region(country, base, admin)}")
        base = ""
    if hinted:
        draft.region = hinted
    elif county_only:
        if draft.region and rg.bare(country, draft.region) != base:
            notes.append(
                f"the model's region {draft.region!r} left out: the notes name no place and no "
                "photo has GPS, so the journey's base county stands"
            )
        draft.region = base
    draft.region = rg.bare(country, draft.region)
    problem = rg.valid_region(country, draft.region, admin)
    if problem and hinted:
        errors.append(f"region: {problem}")
    elif problem:
        notes.append(f"the model's region left out: {problem}")
        draft.region = ""
    if draft.region and not problem and not rg.style(country).regions and not admin:
        notes.append(f"region {draft.region!r} not checked: no gazetteer admin rows for {country}")

    found = places.regions_by_gps(gazetteer, points, country) if gazetteer and country else []
    if not draft.region and found:
        draft.region, draft.more_regions = found[0], found[1:3]
        labels = ", ".join(rg.label(country, r) for r in found[:3])
        notes.append(f"region from the photos' GPS: {labels}")
    if not draft.region and base:
        draft.region = base
        notes.append(f"region from the journey's base county: {rg.label(country, base)}")

    if county_only and not (hints.get("place") or "").strip():
        draft.place_line = ""
    if not draft.place_line:
        draft.place_line = rg.place_line(country, [draft.region, *draft.more_regions])
        if found:
            source = "the photos' GPS"
        elif draft.region and draft.region == base:
            source = "the journey's base county"
        elif draft.region:
            source = "the region"
        else:
            source = "no photo GPS matched a region"
        notes.append(
            f"no place line in the notes: used {draft.place_line!r} ({source}); "
            "check it before publishing"
        )
    return notes, errors


def _verify_place(
    draft: ai.Draft, candidates, gazetteer: Path | None, named: str, hints: dict
) -> list[str]:
    """The owner's rule for a public place name: named in the notes, facts or
    places (``named``; the area and region he gave by hand count too), and near
    a placed photo where the gazetteer can tell. A failing area is dropped; a
    failing place line becomes the region line."""
    notes: list[str] = []
    hinted_area = (hints.get("area") or "").strip()
    sources = f"{named}\n{hinted_area}\n{hints.get('region') or hints.get('county') or ''}"
    if draft.area and draft.area != hinted_area and places.check_place_names(draft.area, sources):
        notes.append(f"area {draft.area!r} left out: the notes and facts don't name it")
        draft.area = ""
    regions = [r for r in [draft.region, *draft.more_regions] if r]
    exempt = [draft.country, draft.area, *regions, *(rg.label(draft.country, r) for r in regions)]
    problems = places.check_place_names(
        draft.place_line, sources, gazetteer, _placed_points(draft, candidates), exempt
    )
    if problems:
        line = rg.place_line(draft.country, regions)
        notes.append(
            f"place line {draft.place_line!r} replaced by {line!r}: " + "; ".join(problems)
        )
        draft.place_line = line
    return notes


def _lead_with_feature(
    draft: ai.Draft,
    candidates,
    notes: str,
    facts: str,
    hints: dict,
    require: bool,
    features_fn=None,
) -> tuple[list[str], list[str]]:
    """Lead a place line that is only a place with what the day shows.

    The caption opens with the place line and a reel's YouTube title is that line
    (``day_reels.youtube_title``): a day whose notes named no place got the county alone
    ("County Donegal", the cow reel of 2026-12-06). A place line that already names more
    than a place (the notes' own) stands. Otherwise it becomes ``"<feature>, <place line>"``
    with the feature from, first match wins (``reel_title.choose_feature``): ``--feature``
    or the notes' feature as the model read it (every word in the notes or facts), a named
    feature within ``reel_title.GPS_FEATURE_RADIUS_KM`` of a placed photo's GPS, the model's
    description of a placed photo. With none, a day handing over a reel (``require``) is
    blocked before the Approve; a photo-only day keeps its place line with a warning.
    Returns (notes, errors)."""
    from .. import reel_title as rt

    regions = [r for r in [draft.region, *draft.more_regions] if r]
    places_ = [draft.country, *regions, *(rg.label(draft.country, r) for r in regions)]
    if rt.lead_problem(draft.place_line, places_) is None:
        return [], []
    said = f"{notes}\n{facts}"
    owned = [hints.get("feature") or ""]
    if draft.feature and rt.notes_name(draft.feature, said):
        owned.append(draft.feature)
    placed = [pid for para in draft.paragraphs for pid in para["photos"]]
    feature = rt.choose_feature(
        notes=owned,
        gps=rt.gps_features(_placed_points(draft, candidates), features_fn),
        scene=[draft.alts[pid] for pid in placed if draft.alts.get(pid)],
        places=places_,
    )
    if feature is None:
        why = (
            f"the place line {draft.place_line!r} is only a place, and no feature was found "
            "(none in the notes, none within "
            f"{rt.GPS_FEATURE_RADIUS_KM:g} km of the photos' GPS, no scene description): "
            "name what the day shows with --feature"
        )
        return ([], [f"reel title: {why}"]) if require else ([f"lead line: {why}"], [])
    before = draft.place_line
    draft.place_line = rt.feature_lead(feature.text, before)
    detail = f", {feature.detail}" if feature.detail else ""
    return [
        f"lead line {draft.place_line!r}: the place line {before!r} names only a place, so "
        f"it leads with what the day shows (from the {feature.source}{detail}); check it"
    ], []


def _check_alts(
    draft: ai.Draft, candidates, gazetteer: Path | None, notes: str, facts: str, allowed: str
) -> list[str]:
    """Keep each placed photo's description only if it passes the text's rules
    and the place-name rule; a failing one is dropped (the img gets no alt). A photo
    with no GPS from either source may name no place the gazetteer knows."""
    by_id = {p.id: p for p in candidates}
    placed = {pid for para in draft.paragraphs for pid in para["photos"]}
    regions = [r for r in [draft.region, *draft.more_regions] if r]
    exempt = [draft.country, draft.area, *regions, *(rg.label(draft.country, r) for r in regions)]
    points = _placed_points(draft, candidates)
    warnings = []
    for pid in list(draft.alts):
        alt = draft.alts[pid]
        if pid not in placed:
            del draft.alts[pid]
            continue
        problems = checks.alt_problems(alt, notes, facts, allowed)
        problems += places.check_place_names(
            alt, allowed, gazetteer, points, exempt, skip_first_word=True, text_check=False
        )
        photo = by_id.get(pid)
        if photo is not None and not photo.gps:
            # No GPS from any source: no place but the day's country and region.
            own = [*exempt, photo.place or ""]
            claimed = places.named_places(alt, gazetteer, own, skip_first_word=True)
            problems += [
                f"{name!r} is a place claim, and the photo has no GPS from the track, a "
                "voice note or Google"
                for name in claimed
            ]
        if problems:
            label = (photo.place or "").strip() if photo is not None else ""
            if label:
                draft.alts[pid] = label
                warnings.append(
                    f"{pid}: photo description replaced with its place label "
                    f"{label!r} ({'; '.join(problems)})"
                )
            else:
                del draft.alts[pid]
                warnings.append(f"{pid}: photo description dropped ({'; '.join(problems)})")
    return warnings


def record_used(used: um.UsedMedia, trip: str, day: int, picked) -> int:
    """Record the day's exported photos in the ledger, replacing any rows an
    earlier save of the same day left. Call it only after the site save."""
    use = journal_use(trip, day)
    used.forget(use)
    return sum(used.record(p.phash, use, str(p.path), p.taken) for p in picked)


def post_text(draft: ai.Draft, numbering: dict[str, int], walks=()) -> str:
    """``# Heading``, then each paragraph's words followed by the ``[photo N]`` lines
    of the photos those words describe (JP, 2026-12-11: the words come before the
    photos, not after), then the day's walks as one last paragraph
    (:func:`walk_paragraph`)."""
    out = [f"# {draft.heading}", ""]
    for para in draft.paragraphs:
        if para["text"]:
            out.append(para["text"])
        for pid in para["photos"]:
            out.append(f"[photo {numbering[pid]}]")
        out.append("")
    if walk_paragraph(walks):
        out += [walk_paragraph(walks), ""]
    return "\n".join(out).rstrip() + "\n"


def website_text(draft: ai.Draft, walks=()) -> str:
    """The day's words as the site stores them under the heading (``post.txt`` past
    its ``# Heading`` line), without the ``[photo N]`` lines."""
    texts = [p["text"] for p in draft.paragraphs if p["text"]]
    return "\n\n".join([*texts, walk_paragraph(walks)] if walk_paragraph(walks) else texts)


def walk_paragraph(walks) -> str:
    """The walks' fixed sentences (the ``sentence`` each has in ``walks.json``), in
    the order walked, as one paragraph; no model words them. "" with no walk."""
    return " ".join(w.sentence() for w in walks)


def _crop_4_3(src: Path, dst: Path) -> None:
    im = Image.open(src)
    if im.height > im.width:
        h = int(im.width * 3 / 4)
        top = (im.height - h) // 2
        im = im.crop((0, top, im.width, top + h))
    im.save(dst, "JPEG", quality=90)


def _diff_html(notes: str, final: str) -> str:
    parts = []
    for op, words in checks.word_diff(notes, final):
        text = html.escape(words)
        parts.append(
            f"<ins>{text}</ins>" if op == "+" else f"<del>{text}</del>" if op == "-" else text
        )
    return " ".join(parts)


def _facts_html(draft: ai.Draft | None) -> str:
    if not draft or not draft.suggested_facts:
        return ""
    rows = []
    for f in draft.suggested_facts:
        url = f.get("source_url", "")
        link = (
            f" (<a href='{html.escape(url)}' rel=noopener>{html.escape(url)}</a>)"
            if url.startswith("https://")
            else ""
        )
        rows.append(f"<li>{html.escape(f.get('fact', ''))}{link}</li>")
    return (
        "<h2>Suggested facts — add to the journey's facts file to use</h2>"
        "<p>None of these is in the post. Check each against its source first.</p>"
        f"<ul>{''.join(rows)}</ul>"
    )


def _review(path: Path, all_photos, numbering, result: Result, cost: dict, notes: str = "") -> None:
    alts = result.draft.alts if result.draft else {}
    rows = []
    for p in sorted(all_photos, key=lambda p: (p.taken or datetime.max, p.id)):
        if p.id in numbering:
            state = f"<b>photo {numbering[p.id]}</b>"
            if alts.get(p.id):
                state += f"<br><i>{html.escape(alts[p.id])}</i>"
        elif p.used_in:
            state = f"already used: {html.escape(p.used_in)}"
        elif p.duplicate_of:
            state = f"look-alike of {html.escape(p.duplicate_of)}"
        else:
            state = "not used"
        when = p.taken.strftime("%H:%M") if p.taken else ""
        rows.append(
            f"<tr><td><img src='{html.escape((p.enhanced or p.path).resolve().as_uri())}' "
            "loading=lazy></td>"
            f"<td>{html.escape(p.id)}<br>{when} {html.escape(p.place or '')}</td><td>{state}</td>"
            f"<td>{p.score:.2f}</td><td>{p.sharpness:.2f}</td><td>{p.exposure:.2f}</td>"
            f"<td>{p.colour:.2f}</td><td>{p.faces or ''}</td></tr>"
        )
    issues = "".join(f"<li class=e>{html.escape(e)}</li>" for e in result.errors)
    issues += "".join(f"<li>{html.escape(w)}</li>" for w in result.warnings)
    post = ""
    if result.picks:
        post = html.escape((result.picks / "post.txt").read_text(encoding="utf-8"))
    changes = ""
    if result.draft and notes.strip():
        changes = (
            "<h2>Changes from your notes</h2><p>Inserted words are <ins>underlined</ins>, "
            "removed words <del>struck</del>.</p>"
            f"<p class=diff>{_diff_html(notes, _final_text(result.draft, result.walks))}</p>"
        )
    path.write_text(
        f"""<!doctype html><meta charset=utf-8><title>Journal day review</title>
<style>body{{font:15px system-ui;margin:16px}}img{{max-width:220px}}td{{padding:4px 8px;vertical-align:top}}
.e{{color:#b00;font-weight:600}}pre{{white-space:pre-wrap;background:#f4f4f4;padding:8px}}
ins{{background:#d8f5d8;text-decoration:underline}}del{{background:#f8d8d8;color:#700}}
.diff{{background:#f9f9f9;padding:8px;line-height:1.6}}</style>
<h1>{"Blocked" if result.errors else "Ready to look over"}</h1><ul>{issues or "<li>no problems found</li>"}</ul>
<p>AI: {html.escape(json.dumps(cost))}</p>{changes}{_facts_html(result.draft)}<h2>post.txt</h2><pre>{post}</pre>
<h2>Photos</h2><table><tr><th></th><th>file</th><th>use</th><th>score</th><th>sharp</th><th>exposure</th>
<th>colour</th><th>faces?</th></tr>{"".join(rows)}</table>""",
        encoding="utf-8",
    )


# Beside post.txt in "<YYYY-MM-DD> post picks": what the phone journal page shows before a
# save (the AI's changes, the warnings, the suggested facts) and fills in (each
# photo's description and the day's place), so the phone sees what review.html shows.
REVIEW_FILE = "review.json"
REVIEW_SCHEMA = "journal-review/1"


def phone_review(
    notes: str, draft: ai.Draft, caps: dict, warnings, day: int, trip: str, walks=()
) -> dict:
    return {
        "schema": REVIEW_SCHEMA,
        "trip": trip,
        "day": day,
        "changes": [[op, words] for op, words in checks.word_diff(notes, _final_text(draft, walks))]
        if notes.strip()
        else [],
        "warnings": list(warnings),
        "suggested_facts": [dict(f) for f in draft.suggested_facts],
        "alts": dict(caps.get("alts") or {}),
        "place": dict(caps.get("place") or {}),
        "walks": [w.sentence() for w in walks],
    }


def _final_text(draft: ai.Draft, walks=()) -> str:
    """The post's words as published: the heading, the paragraphs and, with ``walks``,
    the walk paragraph (so the Approve preview's diff shows it as added)."""
    texts = [draft.heading, *(p["text"] for p in draft.paragraphs if p["text"])]
    return "\n\n".join([*texts, walk_paragraph(walks)] if walk_paragraph(walks) else texts)


def pick_record(measured, skipped, candidates, numbering, draft, limit, keep_all=False) -> dict:
    """``picks.json``: every photo by file and sha256, whether it was picked, and the
    rule (or the draft's placement) behind it, fixed before the day's Approve.

    With ``keep_all`` (``--keep-all-photos``) a photo past the website's 10 is
    ``over-the-limit``, a picked photo no paragraph took is ``kept-after-text`` (on
    the website after the last paragraph, with no ``[photo N]`` line), and one left
    out because the model saw a face in it is ``face``."""
    placed_in = {}
    if draft:
        for k, para in enumerate(draft.paragraphs, 1):
            for pid in para["photos"]:
                placed_in.setdefault(pid, k)
    how = ""
    if draft:
        how = draft.pick_note or f"the {draft.backend} draft's photo placement"
    rows = []
    for p in ph.in_capture_order(measured):
        row = {"file": p.id, "sha256": p.sha256, "number": numbering.get(p.id)}
        if p.used_in:
            row.update(picked=False, rule="used-elsewhere", reason=f"already used in {p.used_in}")
        elif p.duplicate_of:
            row.update(
                picked=False,
                rule="look-alike",
                reason=(
                    f"look-alike of {p.duplicate_of} (within 5 pHash bits, or 16 shot within "
                    "60 s); the better-scoring shot stays"
                ),
            )
        elif p not in candidates:
            rule = "over-the-limit" if keep_all else "not-a-candidate"
            row.update(picked=False, rule=rule, reason=p.pick_rule)
        elif p.id in numbering and p.id in placed_in:
            row.update(
                picked=True,
                rule="placed",
                reason=f"candidate: {p.pick_rule}; placed in paragraph {placed_in[p.id]} by {how}",
            )
        elif p.id in numbering:
            row.update(
                picked=True,
                rule="kept-after-text",
                reason=(
                    f"candidate: {p.pick_rule}; no paragraph took it ({how}): on the "
                    "website after the last paragraph, with no [photo N] line"
                ),
            )
        elif keep_all and draft and p.id in draft.faces:
            row.update(
                picked=False,
                rule="face",
                reason=f"candidate: {p.pick_rule}; the model saw a face in it ({how})",
            )
        else:
            row.update(
                picked=False,
                rule="candidate-not-placed",
                reason=f"candidate: {p.pick_rule}; no paragraph took it ({how})",
            )
        rows.append(row)
    return {
        "schema": PICKS_SCHEMA,
        "candidate_limit": limit,
        "placement": how,
        "photos": rows,
        "unreadable": list(skipped),
    }


def _reel_stills(folder: Path, names, by_name: dict, keep_order: bool) -> tuple[list, list[str]]:
    """The reel's stills as measured photos of the day's folder: in the day's capture
    order (``photos.capture_order``), or as given with ``keep_order``. Returns (photos, errors)."""
    errors, chosen = [], []
    for name in names:
        bare = Path(name).name
        photo = by_name.get(bare)
        if photo is None or Path(name).parent not in (Path("."), Path(folder)):
            errors.append(f"reel still {name}: not one of the day's readable photos in {folder}")
            continue
        if photo in chosen:
            errors.append(f"reel still {bare} is listed twice")
            continue
        chosen.append(photo)
    if not keep_order:
        chosen = ph.in_capture_order(chosen)
    return chosen, errors


def _measure_day(folder: Path, out: Path, result: Result) -> tuple[list, list[str]]:
    """Enhance every photo in ``folder`` (``enhance``), then measure it on the enhanced
    pixels and the original's EXIF. Returns (measured, skipped). A photo nothing can
    open is skipped, as before; one that opens but can't be enhanced is an error that
    names it (``result.errors``), never measured, picked or published raw. Enhanced
    files this run did not use are removed from ``<out>/enhanced/``."""
    cache = out / en.ENHANCED_DIR
    measured, skipped, kept = [], [], []
    for path in ph.list_photos(folder):
        try:
            enhanced = en.enhance(path, cache)
        except en.EnhanceError as exc:
            try:
                ph.open_upright(path)
            except Exception as unreadable:  # one unreadable photo must not stop the day
                skipped.append(f"{path.name}: {unreadable}")
            else:
                result.errors.append(str(exc))
            continue
        kept.append(enhanced)
        if blurred := en.plates_blurred(enhanced):
            result.warnings.append(f"{path.name}: licence plates blurred ({blurred})")
        try:
            measured.append(ph.measure(path, enhanced))
        except Exception as exc:
            skipped.append(f"{path.name}: {exc}")
    en.prune(cache, kept)
    return measured, skipped


def keep_given_order(draft: ai.Draft, photos) -> None:
    """``--keep-photos``: every photo placed once, in the given order. Each stays in
    the paragraph the draft put it in where that keeps the order, else it moves up to
    the paragraph of the photo after it (the last paragraph for the last photo)."""
    where = {pid: k for k, para in enumerate(draft.paragraphs) for pid in para["photos"]}
    if not draft.paragraphs:
        draft.paragraphs = [{"text": "", "photos": []}]
    for para in draft.paragraphs:
        para["photos"] = []
    ceiling = len(draft.paragraphs) - 1
    for p in reversed(list(photos)):
        ceiling = min(ceiling, where.get(p.id, ceiling))
        draft.paragraphs[ceiling]["photos"].insert(0, p.id)


KEEP_BOTH = "give --keep-photos or --keep-all-photos, not both"
KEEP_ALL_HINT = (
    "place each photo under the paragraph whose words describe it; every photo goes on "
    "the website, and those you place nowhere follow the last paragraph"
)


def _keep_after_text(draft: ai.Draft, candidates, numbering: dict, result: Result) -> None:
    """``--keep-all-photos``: each candidate no paragraph took is numbered after the
    placed ones, in capture order, so it goes on the website after the last
    paragraph with no ``[photo N]`` line (``post_text`` writes lines only for placed
    photos). One the model saw a face in is left out, never published unseen; one
    OpenCV saw a possible face in is warned about, as a placed one is."""
    faced = set(draft.faces)
    for p in candidates:
        if p.id in numbering:
            continue
        if p.id in faced:
            result.warnings.append(f"{p.id}: the model saw a face in it; left off the website")
            continue
        numbering[p.id] = len(numbering) + 1
        if p.faces:
            result.warnings.append(
                f"{p.id}: OpenCV saw {p.faces} possible face(s); look before posting"
            )
    if len(numbering) > checks.MAX_PHOTOS:  # never: the candidates are capped at it
        result.errors.append(
            f"{len(numbering)} photos; the journal takes at most {checks.MAX_PHOTOS}"
        )


DRAFT_NAME = "draft.json"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _save_draft(out: Path, notes: str, candidates, draft: ai.Draft) -> None:
    """The model's reply data, with a hash of the notes and the candidate ids it was written
    from, so a rerun into ``out`` can keep it (``_keep_draft``)."""
    record = {
        "notes_sha": _sha(notes),
        "candidates": [p.id for p in candidates],
        "data": ai.draft_data(draft, candidates),
    }
    (out / DRAFT_NAME).write_text(
        json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def _keep_draft(
    out, notes, facts, candidates, backend, *, client=None, runner=None, provider="claude"
):
    """``(draft, status)`` from the last run's ``draft.json`` when it was written from these
    notes and these photos, else None. The saved draft is re-checked against the notes and
    the current facts; only the sentences still flagged go back to the model, the rest stay
    byte for byte."""
    try:
        record = json.loads((out / DRAFT_NAME).read_text(encoding="utf-8"))
        data = record["data"]
        ids = record["candidates"]
        same = record["notes_sha"] == _sha(notes) and ids == [p.id for p in candidates]
        found = ai._problems(data, candidates, notes, facts) if same else None
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if found is None:
        return None
    sentences = list(dict.fromkeys([*found["flagged"], *(s for s, _ in found["added"])]))
    swaps: dict[str, str] = {}
    if sentences:
        swaps = ai.rewrite_sentences(
            sentences, notes, facts, backend=backend, client=client, provider=provider,
            **({"run": runner} if runner else {}),
        )  # fmt: skip
        for para in data["paragraphs"]:
            for old, new in swaps.items():
                para["text"] = para["text"].replace(old, new)
    draft = ai._draft_from(data, candidates, backend, {})
    if swaps:
        _save_draft(out, notes, candidates, draft)
        n = len(swaps)
        return draft, f"draft: kept, {n} sentence{'' if n == 1 else 's'} rewritten"
    return draft, "draft: kept from previous run"


def run(
    folder: Path,
    notes: str,
    day: int,
    out: Path,
    trip: str,
    backend: str = "none",
    facts: str = "",
    gazetteer: Path | None = None,
    hints: dict | None = None,
    limit: int = 16,
    reel_video_id: str = "",
    recording_date: str = "",
    reel_quote: str = "",
    reel_quote_source: dict | None = None,
    reel_place: str = "",
    reel_at: str | None = None,
    reel_photo_post_at: str | None = None,
    reel_approved_in_chat: str | None = None,
    reel_platforms: list[str] | None = None,
    used: um.UsedMedia | None = None,
    client=None,
    runner=None,
    facts_file: str = "",
    gps_sidecar: Path | None = None,
    gps_bounds: tuple | None = None,
    gps_originals: Path | None = None,
    reel_stills=(),
    reel_focus: dict | None = None,
    reel_seconds: float | None = None,
    reel_keep_order: bool = False,
    keep_photos: bool = False,
    keep_all_photos: bool = False,
    gpx_dir: Path | None = None,
    gpx_files=(),
    voice_notes: Path | None = None,
    time_zone: str = "",
    research: bool = False,
    research_run=None,
    fresh_draft: bool = False,
    llm: dict | None = None,
) -> Result:
    if keep_photos and keep_all_photos:
        raise ValueError(KEEP_BOTH)
    out.mkdir(parents=True, exist_ok=True)
    result = Result(out=out)
    # A plan or review page from an earlier run never stands for this one.
    (out / REEL_PLAN_NAME).unlink(missing_ok=True)
    (out / REVIEW_PAGE).unlink(missing_ok=True)
    (out / PREVIEW_PAGE).unlink(missing_ok=True)
    measured, skipped = _measure_day(folder, out, result)
    result.warnings += [f"skipped {s}" for s in skipped]
    if result.errors:  # a photo that could not be enhanced: never picked or published raw
        _review(out / REVIEW_PAGE, [], {}, result, {"backend": backend}, notes)
        pv.write_preview(
            out / PREVIEW_PAGE, result=result, photos=[], caps={}, trip=trip, day=day, facts=facts
        )
        (out / "run.json").write_text(
            json.dumps({"errors": result.errors, "preview": PREVIEW_PAGE}, indent=2)
        )
        return result
    if not measured:
        # A stop like any other check: the review page says why the day is blocked.
        result.errors.append(f"no readable photos in {folder}")
        _review(out / REVIEW_PAGE, [], {}, result, {"backend": backend}, notes)
        pv.write_preview(
            out / PREVIEW_PAGE, result=result, photos=[], caps={}, trip=trip, day=day, facts=facts
        )
        (out / "run.json").write_text(
            json.dumps({"errors": result.errors, "preview": PREVIEW_PAGE}, indent=2)
        )
        return result

    # Capture order first (EXIF time and offset, else file time, else input order):
    # the floor every placement stands on.
    result.warnings += ph.capture_order(measured)
    # GPS before anything places a photo, in the owner's order (``track``): the GPX
    # track at the photo's capture time; else a voice note's time (may lag); else
    # Google (EXIF from a Google Photos full original, else the sidecar's map pin);
    # else the day's county. A copy with neither GPS nor a camera make/model is a
    # re-encoded or stripped download, not the original: said before the Approve.
    stripped = sorted(p.id for p in measured if ph.not_original(p))
    if stripped:
        result.warnings.append(
            f"not the original: {', '.join(stripped)} carry no EXIF GPS and no camera make or "
            "model (a re-encoded or stripped copy, such as a Drive share or a plain download); "
            "use the camera's full-original files"
        )
    sidecar = gps_sidecar if gps_sidecar is not None else Path(folder) / gp.SIDECAR_NAME
    try:
        entries, sidecar_warnings = gp.load_sidecar(sidecar)
    except ValueError as exc:
        result.errors.append(f"GPS sidecar: {exc}")
        entries, sidecar_warnings = [], []
    originals = gp.read_originals(gps_originals)
    gps_records, gps_warnings = gp.resolve(measured, entries, gps_bounds, originals)
    for pid in stripped:
        gps_records[pid]["original"] = False
    result.warnings += sidecar_warnings + gps_warnings
    day_track, placement, zone = _track_sources(
        result, measured, gps_records, gps_bounds, gpx_dir, gpx_files, voice_notes, time_zone
    )
    gps_doc = gp.record_doc(gps_records, sidecar, gps_originals)
    gps_doc.update(gpx=list(day_track.files), voice_notes=str(voice_notes or ""))
    (out / gp.RECORD_NAME).write_text(
        json.dumps(gps_doc, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    result.track, result.zone = day_track, zone
    result.walks = wk.find_walks(day_track)
    wk.attach_photos(result.walks, placement.utc)

    use = journal_use(trip, day)
    if used is not None and not keep_photos:  # --keep-photos: his choice stands.
        n = um.mark_used(measured, used, current_use=use)
        if n:
            result.warnings.append(f"{n} photo(s) already used elsewhere were left out")
    if not keep_photos and not keep_all_photos:  # --keep-all-photos: look-alikes stay.
        ph.mark_duplicates(measured)
    # The notes name the places a photo may be called, never where a photo is: only a
    # photo's coordinates place it (the nearest place the notes name within 4 km), and
    # a photo with none takes the day's county.
    note_places = places.places_in_notes(gazetteer, notes) if gazetteer else []
    researched, research_record = [], None
    if research and backend != "none":
        researched, research_record = _research(
            result, notes, measured, note_places, research_run, use,
            (llm or {}).get("research", "claude"),
        )  # fmt: skip
        note_places = note_places + rs.note_places(researched)
        if researched:
            extra = rs.facts_text(researched)
            facts = f"{facts}\n\n{extra}" if facts.strip() else extra
    places.assign(measured, note_places)
    for p in measured:
        if not p.place and not p.place_source:
            p.place_source = places.BY_COUNTY
    if keep_photos:  # Every photo, in file-name order: no re-pick, re-sort or drop.
        candidates = list(measured)
        for p in candidates:
            p.pick_rule = "kept as given (--keep-photos)"
    elif keep_all_photos:  # Every photo of the day, the website's 10 at most.
        candidates = ph.keep_every_photo(measured, checks.MAX_PHOTOS)
    else:
        candidates = ph.choose_candidates(measured, limit)
    ai_hints = hints
    if keep_photos:
        ai_hints = dict(hints or {}, photos="place every photo, in label order, P1 first")
    elif keep_all_photos:
        ai_hints = dict(hints or {}, photos=KEEP_ALL_HINT)
    # The floor: no place in the notes and no GPS. Every photo takes the county of the
    # journey's base (or --region), in capture order, and the preview says so plainly.
    county_only = not note_places and not any(p.gps for p in measured)

    draft_llm = (llm or {}).get("draft", "claude")
    try:
        with spend.run_scope(use):
            kept = None
            if backend in ("api", "claude-cli") and not fresh_draft:
                kept = _keep_draft(
                    out, notes, facts, candidates, backend, client=client, runner=runner,
                    provider=draft_llm,
                )  # fmt: skip
            if kept:
                draft, result.draft_status = kept
            elif backend == "api":
                draft = ai.via_api(notes, candidates, facts, ai_hints, client=client)
            elif backend == "claude-cli":
                draft = ai.via_cli(
                    notes, candidates, facts, ai_hints, provider=draft_llm,
                    **({"run": runner} if runner else {}),
                )  # fmt: skip
            else:
                draft = ai.without_ai(notes, candidates, ai_hints)
                # No model ran: a measured zero, so the receipt says 0, not "not counted".
                spend.record_usage(
                    "journal_draft",
                    spend.NO_MODEL,
                    {"input_tokens": 0, "output_tokens": 0, "usd": 0},
                )
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        result.errors.append(str(exc))
        draft = None
    # The day's date: the owner's --recording-date, else the first photo's date.
    taken = sorted(p.taken for p in measured if p.taken)
    day_iso = recording_date or (taken[0].strftime("%Y-%m-%d") if taken else "")
    if draft:
        # A day is named by its date (owner, 2026-12-08): never "Day N: ..." in a heading,
        # and notes headed only "Day N" get the date as their heading.
        draft.heading = without_day_number(draft.heading) or day_date_label(day_iso)
    result.draft = draft
    if draft and not result.draft_status:
        result.draft_status = "draft: written fresh"
        if backend in ("api", "claude-cli"):
            _save_draft(out, notes, candidates, draft)
    if draft and keep_photos:
        keep_given_order(draft, candidates)

    hints = hints or {}
    numbering: dict[str, int] = {}
    inserted: list[str] = []
    if draft:
        place_names = " ".join(p.name for p in note_places)
        fill_notes, fill_errors = _fill_place(draft, candidates, gazetteer, hints, county_only)
        named = "\n".join([notes, facts, place_names])
        # The day's number and date are known, not invented: a heading the date filled in
        # (notes headed only "Day N") passes the checks.
        dated_notes = f"{notes}\nDay {day}\n{day_date_label(day_iso)}"
        place_notes = fill_notes + _verify_place(draft, candidates, gazetteer, named, hints)
        result.place_notes = place_notes
        result.warnings += place_notes
        result.errors += fill_errors
        allowed = checks.allowed_text(draft, notes, facts, place_names)
        errors, warnings = checks.check(draft, candidates, dated_notes, facts, place_names)
        result.errors += errors
        result.warnings += draft.warnings
        result.warnings += warnings
        result.warnings += _check_alts(draft, candidates, gazetteer, notes, facts, allowed)
        inserted = checks.inserted_words(dated_notes, _final_text(draft), facts)
        if inserted:
            result.warnings.append(
                "words not in your notes or facts (check none adds a claim): "
                + ", ".join(inserted[:30])
            )
        for para in draft.paragraphs:
            for pid in para["photos"]:
                numbering.setdefault(pid, len(numbering) + 1)
        if keep_all_photos:
            _keep_after_text(draft, candidates, numbering, result)
        by_id_ = {p.id: p for p in measured}
        no_gps = [pid for pid in numbering if not by_id_[pid].gps]
        if no_gps:
            result.warnings.append(
                f"no GPS for {len(no_gps)} photo(s): time order and county used ("
                + gp.missing_note([f"photo {numbering[pid]} ({pid})" for pid in no_gps])
                + ")"
            )
        voiced = [pid for pid in numbering if by_id_[pid].gps_source == tk.VOICE]
        if voiced:
            note = (
                f"{tk.VOICE_FLAG}: placed by a voice note's time (no GPX track at that time) "
                f"for {', '.join(f'photo {numbering[pid]}' for pid in voiced)}"
            )
            result.place_notes.append(note)
            result.warnings.append(note)
        pinned = [pid for pid in numbering if by_id_[pid].gps_source == gp.PIN]
        if pinned:
            note = (
                f"place checked partly on Google Photos map pins (less sure than a camera fix) "
                f"for {', '.join(f'photo {numbering[pid]}' for pid in pinned)}"
            )
            result.place_notes.append(note)
            result.warnings.append(note)

    if result.walks:
        _name_walks(result.walks, note_places, gazetteer, draft)
        (out / WALKS_NAME).write_text(
            json.dumps(
                {
                    "schema": WALKS_SCHEMA,
                    "time_zone": time_zone,
                    "walks": [w.as_dict(zone) for w in result.walks],
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    else:
        (out / WALKS_NAME).unlink(missing_ok=True)

    lead_errors: list[str] = []
    if draft and not result.errors:
        lead_notes, lead_errors = _lead_with_feature(
            draft, candidates, notes, facts, hints, bool(reel_stills or reel_video_id)
        )
        result.place_notes += lead_notes
        result.warnings += lead_notes

    places_flag = ""
    if draft and county_only:
        why = "no GPS, no places in notes" if gazetteer else "no GPS, no gazetteer for the notes"
        places_flag = (
            f"Places: county only ({why})"
            if draft.region
            else f"Places: country only ({why}, no base county for the journey)"
        )
        result.warnings.insert(0, places_flag)
    when = min((p.taken for p in measured if p.taken), default=None)
    # Each published photo's place label, in photo order: the route in the first comment.
    by_pid = {p.id: p for p in measured}
    photo_places = [
        by_pid[pid].place or ""
        for pid, _ in sorted(numbering.items(), key=lambda kv: kv[1])
        if pid in by_pid
    ]
    caps = (
        captions(
            draft, trip, day, numbering, when=when, photo_places=photo_places, walks=result.walks
        )
        if draft
        else {}
    )
    if draft and not result.errors:
        for key, last, most in (
            ("facebook", "", 0),
            ("instagram", INSTAGRAM_BIO_LINE, INSTAGRAM_CAPTION_MAX),
        ):
            result.errors += [
                f"{key} caption: {p}"
                for p in checks.caption_problems(
                    caps[key]["caption"], draft.place_line, draft.country, last, most
                )
            ]

    by_id = {p.id: p for p in measured}
    reel_plan = None
    if reel_stills and draft and not result.errors:
        reel_plan = _plan_reel(
            result, folder, out, reel_stills, by_id, gps_records, reel_focus, reel_seconds,
            reel_keep_order, shown_text(reel_quote, reel_quote_source),
        )  # fmt: skip
    # After the reel's own plan checks, so the review page lists those too.
    result.errors += lead_errors
    if draft and not result.errors:
        # Named by the day's date, as the phone's "Load from Drive" looks for it first:
        # the day's date (above). "Day N post picks" is left only for a day with no date
        # at all, and says so.
        picks = out / (f"{day_iso} post picks" if day_iso else f"Day {day} post picks")
        if not day_iso:
            result.warnings.append(
                "no date for the picks folder (no --recording-date, no photo date): "
                f"named {picks.name!r}"
            )
        insta = out / "instagram"
        for d in (picks, insta):
            d.mkdir(parents=True, exist_ok=True)
            for old in d.glob("*.jpg"):
                old.unlink()
        for pid, n in numbering.items():
            target = picks / f"{n:02d}.jpg"
            ph.export_jpeg(ph.pixels(by_id[pid]), target, PUBLISH_DIM)
            _crop_4_3(target, insta / target.name)
            result.picked.append(by_id[pid])
        (picks / "post.txt").write_text(post_text(draft, numbering, result.walks), encoding="utf-8")
        (picks / REVIEW_FILE).write_text(
            json.dumps(
                phone_review(notes, draft, caps, result.warnings, day, trip, result.walks),
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (out / "captions.json").write_text(
            json.dumps(caps, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        result.picks = picks
        if reel_plan is not None:
            from ..pipeline.photos.reel_plan import write_plan

            write_plan(reel_plan, out / REEL_PLAN_NAME)
        if reel_video_id:
            from ..publishing.day_reels import reel_caption

            # No platforms unless the owner names them (``--reel-platform``), and no "at"
            # unless one is given: day-reels books it about 3 h after the day's photo
            # post went live, at a calendar slot, on all three unless named (R11, R2, R10). "photo_post_at" is the owner's word on that time for a
            # photo post published outside the media bridge.
            # Over Instagram's limit the body is cut, never the bio line; day-reels
            # gives Facebook and YouTube the words without that line (R15).
            reel = {
                "schema": REEL_SCHEMA,
                "video_file_id": reel_video_id,
                "caption": reel_caption(caps["instagram"]["caption"]),
                "recording_date": day_iso,
                "journal_url": journal_url(trip, day),
            }
            if reel_quote.strip():
                reel["quote"] = " ".join(reel_quote.split())
                if reel_quote_source is not None:
                    reel["quote_source"] = reel_quote_source
            if reel_place.strip():
                reel["place"] = reel_place.strip()
            if reel_at is not None:
                reel["at"] = reel_at
            if reel_photo_post_at is not None:
                reel["photo_post_at"] = reel_photo_post_at
            if reel_approved_in_chat is not None:
                reel["approved_in_chat"] = reel_approved_in_chat
            if reel_platforms:
                reel["platforms"] = list(reel_platforms)
            from ..publishing.day_reel_schedule import owner_stated_time
            from ..publishing.day_reels import parse_request

            # Refuse what day-reels would refuse (or hold) now, not an hour from now.
            try:
                parse_request("day-reel-request.json", json.dumps(reel))
                if reel_photo_post_at is not None:
                    try:
                        owner_stated_time(reel_photo_post_at)
                    except ValueError as exc:
                        raise ValueError(f"photo_post_at {exc}") from None
            except ValueError as exc:
                result.errors.append(f"day-reel request not written: {exc}")
            else:
                (out / "day-reel-request.json").write_text(
                    json.dumps(reel, indent=2, ensure_ascii=False), encoding="utf-8"
                )

    (out / PICKS_NAME).write_text(
        json.dumps(
            pick_record(measured, skipped, candidates, numbering, draft, limit, keep_all_photos),
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    cost = draft.usage if draft else {}
    day_label = (rg.label(draft.country, draft.region) or draft.country) if draft else ""
    _review(out / REVIEW_PAGE, measured, numbering, result, {"backend": backend, **cost}, notes)
    pv.write_preview(
        out / PREVIEW_PAGE,
        result=result,
        photos=measured,
        caps=caps,
        trip=trip,
        day=day,
        facts=facts,
    )
    record = {
        "day": day,
        "trip": trip,
        "backend": backend,
        "preview": PREVIEW_PAGE,
        "usage": cost,
        "facts_file": facts_file,
        "research": research_record,
        "errors": result.errors,
        "warnings": result.warnings,
        "place_notes": result.place_notes,
        "places_flag": places_flag,
        "walks": [w.as_dict(zone) for w in result.walks],
        "inserted_words": inserted,
        "draft_status": result.draft_status,
        "draft": asdict(draft) if draft else None,
        "captions": caps,
        "photos": [
            {
                "id": p.id,
                "score": p.score,
                "sharpness": p.sharpness,
                "exposure": p.exposure,
                "colour": p.colour,
                "faces": p.faces,
                "taken": p.taken.isoformat() if p.taken else None,
                "time_source": p.time_source,
                "order": p.order,
                "gps": p.gps,
                "gps_source": p.gps_source,
                "camera": p.camera,
                "sha256": p.sha256,
                "pick_rule": p.pick_rule,
                "place": p.place,
                "place_source": p.place_source,
                "place_label": p.place or day_label,
                "duplicate_of": p.duplicate_of,
                "used_in": p.used_in,
                "candidate": p in candidates,
                "number": numbering.get(p.id),
                **p.parts,
            }
            for p in measured
        ],
    }
    (out / "run.json").write_text(
        json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return result


def _track_sources(result, measured, records, bounds, gpx_dir, gpx_files, voice_notes, time_zone):
    """Sources 1 and 2 (``track``) over the Google fixes ``gps.resolve`` settled:
    returns ``(track, placement, zone)`` and adds what it did to ``result``."""
    try:
        zone = tk.zone_named(time_zone)
    except ValueError as exc:
        result.errors.append(f"--time-zone: {exc}")
        zone = None
    paths = [Path(p) for p in gpx_files or ()] + tk.gpx_files(gpx_dir)
    day_track, track_warnings = tk.load_track(paths)
    if gpx_dir is not None and not Path(gpx_dir).is_dir():
        result.warnings.append(f"GPX folder {gpx_dir}: not found; no track used")
    elif paths and not day_track:
        result.warnings.append("GPX: no usable track point in " + ", ".join(p.name for p in paths))
    try:
        voice, voice_warnings = tk.load_voice_notes(voice_notes, day_track, zone)
    except ValueError as exc:
        result.errors.append(f"voice notes: {exc}")
        voice, voice_warnings = [], []
    placement = tk.place_photos(measured, day_track, voice, zone, records, bounds)
    result.warnings += track_warnings + voice_warnings + placement.warnings(day_track)
    return day_track, placement, zone


def _name_walks(walks, note_places, gazetteer, draft) -> None:
    """Name each walk's start as a photo is named: the nearest place the notes name
    within 4 km of it, else the county the start lies in, else the day's region."""
    country = draft.country if draft else ""
    for walk in walks:
        probe = ph.Photo(path=Path("walk"), gps=(walk.start.lat, walk.start.lon))
        places.assign([probe], note_places)
        if probe.place:
            walk.place, walk.place_is_county = probe.place, False
            continue
        found = (
            places.regions_by_gps(gazetteer, [probe.gps], country) if gazetteer and country else []
        )
        region = found[0] if found else (draft.region if draft else "")
        walk.place = rg.label(country, region) if region else country
        walk.place_is_county = True


def plan_reel_only(
    folder: Path, out: Path, names, *, keep_order=False, focus=None, seconds=None, quote="",
    gpx_dir=None, gpx_files=(), voice_notes=None, time_zone="",
) -> Result:  # fmt: skip
    """``--reel-only``: the photo reel's plan alone, into ``out``. The day's photos are
    measured, put in capture order and given their GPS as :func:`run` does (the
    Google fixes, then the GPX track and voice notes over them, :func:`_track_sources`);
    nothing else is built (no model call, draft, captions or picks)."""
    from ..pipeline.photos.reel_plan import write_plan

    out.mkdir(parents=True, exist_ok=True)
    result = Result(out=out)
    (out / REEL_PLAN_NAME).unlink(missing_ok=True)
    measured, skipped = _measure_day(folder, out, result)  # as in run()
    result.warnings += [f"skipped {s}" for s in skipped]
    if result.errors:
        return result
    result.warnings += ph.capture_order(measured)
    try:
        entries, sidecar_warnings = gp.load_sidecar(Path(folder) / gp.SIDECAR_NAME)
    except ValueError as exc:
        result.errors.append(f"GPS sidecar: {exc}")
        return result
    records, gps_warnings = gp.resolve(measured, entries, None, gp.read_originals(None))
    result.warnings += sidecar_warnings + gps_warnings
    _track_sources(result, measured, records, None, gpx_dir, gpx_files, voice_notes, time_zone)
    if result.errors:
        return result
    by_id = {p.id: p for p in measured}
    plan = _plan_reel(
        result, folder, out, names, by_id, records, focus or {}, seconds, keep_order, quote
    )
    if plan is not None:
        write_plan(plan, out / REEL_PLAN_NAME)
    return result


def _plan_reel(
    result, folder, out, names, by_id, gps_records, focus, seconds, keep_order, quote
) -> dict | None:
    """Plan the photo reel before the Approve, or add the error that blocks the day.
    The developed stills it uses are kept in ``<out>/reel-stills/``."""
    from ..pipeline.photos.reel import REEL_SECONDS_PER_STILL, ReelError
    from ..pipeline.photos.reel_plan import make_plan

    stills, errors = _reel_stills(folder, names, by_id, keep_order)
    if errors:
        result.errors += errors
        return None
    if focus and not keep_order:
        result.errors.append(
            "reel focus numbers the stills as given: pass --reel-keep-order with --reel-focus"
        )
        return None
    no_gps = [p.id for p in stills if not p.gps]
    if no_gps:
        result.warnings.append(
            f"reel: no GPS for {len(no_gps)} photo(s): time order and county used ("
            + gp.missing_note(no_gps)
            + ")"
        )
    gps = {}
    for p in stills:
        rec = gps_records.get(p.id) or {}
        if p.gps:
            gps[p.id] = {
                "lat": p.gps[0],
                "lon": p.gps[1],
                "source": p.gps_source,
                "read_at": rec.get("read_at"),
            }
    try:
        return make_plan(
            [p.path for p in stills],
            out / REEL_STILLS_DIR,
            pixels=[ph.pixels(p) for p in stills],
            seconds=seconds or REEL_SECONDS_PER_STILL,
            focus=focus,
            quote=quote,
            gps=gps,
            order_rule="as given" if keep_order else "capture time",
        )
    except ReelError as exc:
        result.errors.append(f"reel plan: {exc}")
        return None
