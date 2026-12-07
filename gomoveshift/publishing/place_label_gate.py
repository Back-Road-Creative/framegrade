"""Hold a queued post whose place label names only a country, before it uploads.

The render-time gates (``content_gates.bare_country_problem`` in the location
invariants and the pre-encode gate, ``bracket_route.common_region``) stop a new
Short from being labelled just "Ireland". Rows queued before those gates existed
still carry the old text, and nothing re-read it before the upload: seven
Clonakilty Shorts sat in the queue titled "Sep 19, 1st stretch: 38 seconds,
Ireland" (2026-12-01).

:func:`place_label_problem` applies the same rule to a queued record, from the
record alone (no network, no GPS): its title's place, the stamped title's body
place, its sampled regions and its bracket label. The drain holds a row this
names (``dispatch.drain_queue(place_label_problem=...)``): no lease, no
transition, no attempt charged, one incident, on every platform. The row
publishes once its text is fixed (a re-render, ``queue sync-short-text``) or the
operator cancels it.

:func:`full_place_problem` then reruns the render's own place rule
(``gps_enrichment.settlement_trace_problem``) on every place the title names and on
the burned on-screen label, against the clip's own GPS fixes (the day's
``gps_points_<date>.json`` and the clip range in ``shorts_ost_audit_<date>.json``):

- a county or state the clip's GPS voted (``sampled_regions``), or the label of a valid
  bracket-route record (a GPS-less drive's county or dated country), stands as it is;
- any other place is a town or a landmark, and stands only when a town of exactly that
  name lies within 0.5 km of the clip's fixes with no same-name beach, head or bay nearby
  out of reach, or when the clip's own fixes sit inside it (a destination POI). A place
  20 km off, a nearby beach's name or the parent drive's A-to-B name fails here;
- a town on a clip with no GPS, a geocoder failure, or GPS sources that can't be found
  fail too (fail closed: hold, never guess). The drain re-checks every pass, so a row held
  for a passing failure posts once the check passes.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .models import PublishRecord

logger = logging.getLogger(__name__)

#: Incident kind the drain writes for a held row.
PLACE_LABEL_HOLD_KIND = "delivery_place_label_hold"

_WEEKDAYS = "monday|tuesday|wednesday|thursday|friday|saturday|sunday"
#: A stamped title's body (``social_generator.STAMPED_BODY_TEMPLATES``), stamp off,
#: lowercased words: "{location}", "{location} on a {weekday}", "{secs} seconds {location}".
_STAMPED_BODY_RE = re.compile(rf"^(?:\d+ seconds )?(?P<place>.+?)(?: on a (?:{_WEEKDAYS}))?$")


def _labels(record: PublishRecord) -> Iterable[Tuple[str, str, str]]:
    """``(where, place, shown)`` for every place label the record would publish:
    the place to judge, and the text to name in the hold."""
    from .anti_spam_gate import title_body, title_place

    youtube = record.payloads.youtube
    if youtube is not None:
        place = title_place(record)
        if place:
            yield "title", place, youtube.title
        body = title_body(record)
        match = _STAMPED_BODY_RE.match(body) if body else None
        if match and not re.fullmatch(r"\d+ seconds(?: on a .+)?", body):
            yield "title", match.group("place"), youtube.title
    for region in record.sampled_regions:
        yield "place label", region, region
    label = (record.bracket_route or {}).get("label")
    if label:
        yield "bracket label", str(label), str(label)


def place_label_problem(record: PublishRecord) -> Optional[str]:
    """Why this record's place label may not publish, ``None`` when it may.

    A label that names only a country ("Ireland", "Ireland in 4K") is refused
    wherever it appears: viewers can't check it against the footage."""
    from ..pipeline.validation.content_gates import bare_country_problem

    for where, place, shown in _labels(record):
        if bare_country_problem(place):
            return (
                f"{where} {shown!r} names only a country, not a place a viewer can check; "
                "re-render the Short or rewrite its text (queue sync-short-text), or cancel it"
            )
    return None


def reel_title_problem(record: PublishRecord, platform: Optional[str] = None) -> Optional[str]:
    """Why a queued reel's title or caption lead may not publish: it names only a place
    (``reel_title.record_problem``: the YouTube title and the first line of the YouTube,
    Facebook and Instagram text). The drain holds it like a bare-country label until its
    text is rewritten (``queue sync-short-text``) or it is cancelled. With ``platform``
    (the row's) only the text that platform posts is judged: another platform's live post
    can't be rewritten, so a hold on its text would never clear."""
    from ..reel_title import record_problem

    problem = record_problem(record, platform)
    if problem is None:
        return None
    return f"{problem}; rewrite its text (queue sync-short-text) or cancel it"


#: A Short's media is ``short_<rank>.<ext>`` (``route_remeasure._RANK``).
_RANK_RE = re.compile(r"short_(\d+)\.", re.IGNORECASE)
#: The clip range and the media's duration may differ by an encode's rounding only.
DURATION_TOLERANCE_S = 1.0
_STAMP_RE = re.compile(r"^[A-Za-z]{3} \d{1,2}, \d+(?:st|nd|rd|th) stretch: (?P<body>.+)$")
_SECONDS_LEAD_RE = re.compile(r"^\d+ seconds, ")
_WEEKDAY_TAIL_RE = re.compile(rf", on a (?:{_WEEKDAYS})$", re.IGNORECASE)
_PLACE_FREE_RE = re.compile(rf"^\d+ seconds on a (?:{_WEEKDAYS})$", re.IGNORECASE)


def _key(text: str) -> str:
    """Lowercased words only: how ``anti_spam_gate.title_place`` compares places."""
    from .anti_spam_gate import _normalize_words

    return " ".join(_normalize_words(str(text)))


def _first_part(label: str) -> str:
    """The place before the first comma outside parentheses: ``"Clonakilty"`` of
    ``"Clonakilty, County Cork"``; a dated label ``"Ireland (Sep 16, 2025)"`` stays whole."""
    depth = 0
    for i, ch in enumerate(label):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            return label[:i].strip()
    return label.strip()


def _strip_drive_lead(body: str) -> str:
    """``body`` without the generator's drive lead (``social_generator.DRIVE_TITLE_LEAD``,
    "Driving through {location}"): "Driving through County Cork" names "County Cork".
    ``lead_repair`` re-titles place-only reels with that lead (2026-12-07)."""
    from ..pipeline.social_generator import DRIVE_TITLE_LEAD

    prefix = DRIVE_TITLE_LEAD.split("{location}", 1)[0]
    if prefix and body.lower().startswith(prefix.lower()):
        return body[len(prefix) :].strip()
    return body


def title_places(record: PublishRecord) -> List[str]:
    """Every place the record's YouTube title names, as the record spells it: each of
    the record's own candidate places (``anti_spam_gate._place_candidates``) the title
    contains, and a stamped title's body place ("Sep 19, 1st stretch: 38 seconds,
    Clonakilty" names "Clonakilty" even when no candidate does)."""
    from .anti_spam_gate import _bare_title, _place_candidates

    youtube = record.payloads.youtube
    if youtube is None:
        return []
    title = _bare_title(youtube.title).strip()
    text = f" {_key(title)} "
    found: List[str] = []
    for place in _place_candidates(record):
        words = _key(place)
        if words and f" {words} " in text and place.strip() not in found:
            found.append(place.strip())
    stamped = _STAMP_RE.match(title)
    if stamped:
        body = stamped.group("body").strip()
        if not _PLACE_FREE_RE.match(body):
            body = _WEEKDAY_TAIL_RE.sub("", _SECONDS_LEAD_RE.sub("", body)).strip()
            place = _first_part(_strip_drive_lead(body))
            if place and _key(place) not in {_key(p) for p in found}:
                found.append(place)
    return found


@dataclass(frozen=True)
class ClipSources:
    """What the render measured the Short's place from."""

    points: Sequence  #: the day's fixes inside the clip range (``[t, lat, lon]``)
    ost_text: str  #: the burned on-screen label
    stages_dir: Path


def stage_dir_candidates(project_name: str, sidecar_path: Optional[str]) -> List[Path]:
    """Where a drive's ``_stages`` may be (``paths.gms_intermediate_dir``): the stage
    cache root, then beside the publish-plan sidecar."""
    from ..paths import gms_intermediate_base

    out = [gms_intermediate_base() / project_name / "_stages"]
    if sidecar_path:
        plan_dir = Path(sidecar_path).parent
        out += [plan_dir / "_stages", plan_dir / project_name / "_stages"]
    return out


def find_clip_sources(
    record: PublishRecord, stage_dirs: Iterable[Path]
) -> Tuple[Optional[ClipSources], str]:
    """``(sources, "")`` for the Short's own clip, or ``(None, why)``.

    The Short is the shorts-audit entry with its media's rank and parent LF and a clip
    range as long as its media. A day with no usable fix writes no ``gps_points`` file,
    so an audit with no points file is a GPS-less clip (no points), not a missing source."""
    from ..pipeline.gps_quality import trim_gps_to_clip_timeline

    found = _RANK_RE.search(Path(str(record.media.path)).name)
    if not found:
        return None, f"cannot read the clip rank from media {record.media.path!r}"
    rank, date = int(found.group(1)), record.recording_date
    tried = []
    for stages in stage_dirs:
        audit_path = stages / f"shorts_ost_audit_{date}.json"
        tried.append(str(audit_path))
        if not audit_path.is_file():
            continue
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        entry = next(
            (
                e
                for e in audit.get("shorts") or []
                if e.get("rank") == rank and e.get("parent_lf_index") == record.lf_index
            ),
            None,
        )
        if entry is None:
            return None, f"{audit_path} has no rank {rank} of LF {record.lf_index}"
        start, end = float(entry["start_sec"]), float(entry["end_sec"])
        if abs((end - start) - float(record.media.duration_seconds)) > DURATION_TOLERANCE_S:
            return None, (
                f"{audit_path} rank {rank} spans {end - start:g} s, the media "
                f"{float(record.media.duration_seconds):g} s"
            )
        points_path = stages / f"gps_points_{date}.json"
        rows = json.loads(points_path.read_text(encoding="utf-8")) if points_path.is_file() else []
        clip = trim_gps_to_clip_timeline([tuple(p) for p in rows], [(start, end)])
        return ClipSources(clip, str(entry.get("ost_text") or ""), stages), ""
    return None, "no shorts audit found (" + ", ".join(tried) + ")"


def _regions(record: PublishRecord) -> Sequence[str]:
    """The regions the clip's GPS voted: the record's own, or for an asset reel cut from
    a drive Short, the drive render's record of the same file
    (``asset_plan.drive_short_regions``)."""
    from .asset_plan import drive_short_regions

    return tuple(record.sampled_regions) or drive_short_regions(record.media.path)


def _backed_without_trace(place: str, record: PublishRecord) -> bool:
    """A county or state the clip's GPS voted, or a valid bracket-route label: the
    render's own region gates already tie these to the clip."""
    from ..pipeline.bracket_route import bracket_record_valid

    key = _key(place)
    backed = set()
    for region in _regions(record):
        county, _, state = (part.strip() for part in region.partition(","))
        backed.update({_key(region), _key(county), _key(state)})
    if bracket_record_valid(record.bracket_route):
        backed.add(_key(record.bracket_route["label"]))
    backed.discard("")
    return key in backed


def _scope(record: PublishRecord) -> Tuple[str, str]:
    """The clip's voted ``(county, state)``: the query scope the render used."""
    for region in _regions(record):
        county, _, state = (part.strip() for part in region.partition(","))
        if county:
            return county, state
    return "", ""


def full_place_problem(
    record: PublishRecord,
    stage_dirs: Iterable[Path],
    *,
    places_fn: Callable[[str], list],
    destination_fn: Callable[[Sequence], Optional[str]],
) -> Optional[str]:
    """Why a place the Short's title or burned label names is not one its clip is at,
    ``None`` when every one is (see the module docstring)."""
    from ..pipeline.bracket_route import bracket_record_valid
    from ..pipeline.gps_enrichment import _coerce_gps_points_to_dicts, settlement_trace_problem
    from ..pipeline.validation.content_gates import bare_country_problem

    sources, why = find_clip_sources(record, stage_dirs)
    labels = [("title", place) for place in title_places(record)]
    if sources is not None and sources.ost_text.strip():
        labels.append(("on-screen label", _first_part(sources.ost_text)))
    county, state = _scope(record)
    for where, place in labels:
        if not _key(place) or bare_country_problem(place) or _backed_without_trace(place, record):
            continue  # a bare country is place_label_problem's to judge
        if sources is None:
            return f"{where} names {place!r}, and the clip's GPS to check it can't be found: {why}"
        if not sources.points:
            if bracket_record_valid(record.bracket_route):
                return (
                    f"{where} names {place!r}, but the clip has no GPS; only the drive's "
                    f"own label {record.bracket_route['label']!r} or its county can stand"
                )
            return f"{where} names {place!r}, but the clip has no GPS to show it is there"
        points = _coerce_gps_points_to_dicts(list(sources.points))
        dom = SimpleNamespace(name=place, county=county, state=state)
        problem = settlement_trace_problem(dom, points, places_fn, rank=record.short_index)
        if problem is None:
            continue
        destination = destination_fn(points)
        if destination and _key(destination) == _key(place):
            continue
        return f"{where} names {place!r}: {problem}"
    return None


def _is_short(record: PublishRecord) -> bool:
    media = getattr(record, "media", None)
    return bool(_RANK_RE.search(Path(str(getattr(media, "path", "") or "")).name))


def row_place_label_check(
    load_record: Callable[[str, int], PublishRecord],
    *,
    places_fn: Optional[Callable[[str], list]] = None,
    destination_fn: Optional[Callable[[Sequence], Optional[str]]] = None,
    stage_dirs_fn: Callable[[str, Optional[str]], List[Path]] = stage_dir_candidates,
    full: bool = True,
) -> Callable[[Mapping[str, Any]], Optional[str]]:
    """``row -> problem`` for ``drain_queue``, reading each row's record with
    ``load_record(project_name, short_index)`` (the drain's own record loader).

    ``full`` adds :func:`full_place_problem` for a Short (media ``short_<rank>``);
    ``places_fn`` / ``destination_fn`` default to the render's own lookups
    (``forward_geocode.forward_geocode_place_hits``,
    ``gps_enrichment._resolve_short_destination``), each answer kept for the pass.

    A record that can't be read is not judged here (``None``): the handler reads the
    same record and already records that failure its own way."""
    if places_fn is None:
        from ..pipeline.forward_geocode import forward_geocode_place_hits as places_fn
    if destination_fn is None:
        from ..pipeline.gps_enrichment import _resolve_short_destination as destination_fn
    cached_places = lru_cache(maxsize=256)(lambda query: tuple(places_fn(query) or ()))
    # One Short is queued once per platform; each row is judged on its own platform's text.
    verdicts: Dict[Tuple[str, int, Optional[str], Optional[str]], Optional[str]] = {}

    def check(row: Mapping[str, Any]) -> Optional[str]:
        sidecar = row["sidecar_path"] if "sidecar_path" in row.keys() else None
        platform = row["platform"] if "platform" in row.keys() else None
        key = (row["project_name"], row["short_index"], sidecar, platform)
        if key not in verdicts:
            verdicts[key] = _check(row, sidecar, platform)
        return verdicts[key]

    def _check(
        row: Mapping[str, Any], sidecar: Optional[str], platform: Optional[str]
    ) -> Optional[str]:
        try:
            record = load_record(row["project_name"], row["short_index"])
        except Exception as exc:  # noqa: BLE001 -- the handler reports an unreadable record
            logger.debug("place label gate: record for delivery %s unreadable: %s", row["id"], exc)
            return None
        problem = place_label_problem(record) or reel_title_problem(record, platform)
        if problem is None and full and _is_short(record):
            problem = full_place_problem(
                record,
                stage_dirs_fn(row["project_name"], sidecar),
                places_fn=cached_places,
                destination_fn=destination_fn,
            )
        return problem

    return check
