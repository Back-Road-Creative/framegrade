"""Re-title a queued reel whose lead names only a place, before its slot, instead of holding it.

The reel-title rule (``reel_title.record_problem``, #911) holds a queued reel whose YouTube
title, or the first line of its YouTube, Facebook or Instagram text, names only a place
("Sep 19, 3rd stretch: County Cork"). Reels queued before the rule still carry such leads,
and the nightly ``sync-short-text`` re-write could not reach them: it refuses a recovery
row and never reads an asset reel. Six reels sat held until their slots passed
(2026-12-07: 409-412, recovery rows; 437/438, an asset reel).

``dispatch-queue`` runs :func:`repair_queue` at the start of every pass, beside the
Instagram hashtag repair and before anything loads a sidecar. For each text of a reel that
still has a non-terminal delivery on that text's platform, a place-only lead has its place
replaced by the generator's own drive lead (``social_generator.DRIVE_TITLE_LEAD``: "Driving
through County Cork"), the words the generator writes when the clip names no feature. Only
a place the post itself names is used (its sampled regions, bracket label, route record or
the stamped body's place), never a bare country, and never a guessed feature.

A rewrite lands only when the new lead passes the reel-title rule, the YouTube final-text
review (``youtube_adapter.short_review_refusal``) for a YouTube title, and every plan gate
(``load_publish_plan`` on exactly the bytes that would land). Everything else in the
sidecar stays byte-identical, including ``reviewed_plan_hash``, so a queued row (a recovery
row too) keeps its ``plan_hash``. A text that can't be fixed stays as it is: the drain still
holds it, and it is named. A post already live keeps the text it went out with here: :func:`live_lead_worklist`
builds the ``tools/retitle_apply.py`` worklist for those (YouTube only), changing nothing.

Every change and everything left held goes into ONE ``reel_leads_retitled`` queue alert per
pass (pushed through the notify outbox; the same summary is raised once) and one
``response_log`` row. ``dispatch-queue`` without ``--apply`` prints what a pass would
change and writes nothing. Local file and queue writes only; never a platform call.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

#: The project name the pass's one summary alert is filed under (it names no item).
REPAIR_PROJECT = "reel-lead-repair"
#: ``response_log.action`` of a pass that changed something.
LOG_ACTION = "reel_lead_repair"

#: ``(platform, field name, payload key, text key, whole text is the lead)``.
_FIELDS = (
    ("youtube", "YouTube title", "youtube", "title", True),
    ("youtube", "YouTube description", "youtube", "description", False),
    ("facebook", "Facebook", "facebook", "description", False),
    ("instagram", "Instagram", "instagram", "caption", False),
)
_WEEKDAYS = "monday|tuesday|wednesday|thursday|friday|saturday|sunday"
_STAMP_RE = re.compile(r"^[A-Za-z]{3} \d{1,2}, \d+(?:st|nd|rd|th) stretch: ")
_SECONDS_RE = re.compile(r"^\d+ seconds, ")
_WEEKDAY_TAIL_RE = re.compile(rf", on a (?:{_WEEKDAYS})$", re.IGNORECASE)

Review = Callable[[Any], Optional[str]]


@dataclass(frozen=True)
class LeadFix:
    """One lead re-titled: ``item`` is ``project#short_index``."""

    item: str
    field: str
    old: str
    new: str
    delivery_ids: Tuple[int, ...] = ()

    def line(self) -> str:
        return f"LEAD_REPAIR {self.item}{_ids(self.delivery_ids)} {self.field}: {self.old!r} -> {self.new!r}"


@dataclass(frozen=True)
class Unrepaired:
    """A place-only lead this pass could not fix: the drain keeps holding it."""

    where: str
    reason: str

    def line(self) -> str:
        return f"LEAD_REPAIR {self.where} not repaired: {self.reason}"


@dataclass
class LeadRepairReport:
    fixed: List[LeadFix] = field(default_factory=list)
    unrepaired: List[Unrepaired] = field(default_factory=list)

    def lines(self) -> List[str]:
        return [f.line() for f in self.fixed] + [u.line() for u in self.unrepaired]

    def summary(self) -> str:
        parts = []
        if self.fixed:
            parts.append(
                "Re-titled before posting (the lead named only a place): "
                + "; ".join(
                    f"{f.item}{_ids(f.delivery_ids)} {f.field} {f.old!r} -> {f.new!r}"
                    for f in self.fixed
                )
            )
        if self.unrepaired:
            parts.append(
                "Still held (rewrite or cancel them): "
                + "; ".join(f"{u.where}: {u.reason}" for u in self.unrepaired)
            )
        return ". ".join(parts)


def _ids(ids) -> str:
    ids = list(ids)
    return f" (delivery {', '.join(str(i) for i in ids)})" if ids else ""


def _one_line(text: Any) -> str:
    return " ".join(str(text).split())


def _first_part(place: str) -> str:
    return place.split(",", 1)[0].strip()


def _body_place(lead: str) -> str:
    """The place of a stamped lead's body ("38 seconds, County Cork, on a Friday" ->
    "County Cork"), or ``""`` for an unstamped lead."""
    from ..pipeline.text_format import split_trailing_hashtags

    text = split_trailing_hashtags(lead)[0].strip()
    stamp = _STAMP_RE.match(text)
    if stamp is None:
        return ""
    body = _WEEKDAY_TAIL_RE.sub("", _SECONDS_RE.sub("", text[stamp.end() :])).strip()
    return _first_part(body)


def _place_match(lead: str, places: List[str], *, bare_ok: bool = False):
    """The match of the longest place ``lead`` names that the post backs, or ``None``. A
    bare country is no place unless ``bare_ok``."""
    from ..pipeline.validation.content_gates import bare_country_problem

    candidates = {p.strip() for p in places if p and p.strip()}
    candidates |= {_first_part(p) for p in list(candidates)}
    body = _body_place(lead)
    if body:
        candidates.add(body)
    for place in sorted(candidates, key=len, reverse=True):
        if not place or (not bare_ok and bare_country_problem(place)):
            continue
        match = re.search(rf"(?<!\w){re.escape(place)}(?!\w)", lead, re.IGNORECASE)
        if match:
            return match
    return None


#: YouTube's own title limit (``PAYLOAD_LIMITS["youtube"].title_max_len``).
_YOUTUBE_TITLE_MAX = 100


def retitle(lead: str, places: List[str], max_len: Optional[int] = None) -> Optional[str]:
    """``lead`` with the longest place it names replaced by the drive lead ("County Cork"
    -> "Driving through County Cork"), or ``None`` when it names no place the post
    backs (a bare country is never one).

    With ``max_len`` (a YouTube title's limit) the added words make room by dropping
    closing hashtags: each is kept, left to right, while it still fits, so the place
    tag that leads them survives first. ``None`` when the words alone don't fit."""
    from ..pipeline.social_generator import DRIVE_TITLE_LEAD
    from ..pipeline.text_format import split_trailing_hashtags

    match = _place_match(lead, places)
    if match is None:
        return None
    new = DRIVE_TITLE_LEAD.format(location=match.group(0))
    title = lead[: match.start()] + new + lead[match.end() :]
    if max_len is None or len(title) <= max_len:
        return title
    body, tags = split_trailing_hashtags(title)
    if len(body) > max_len:
        return None
    for tag in tags.split():
        if len(body) + 1 + len(tag) <= max_len:
            body = f"{body} {tag}"
    return body


def _default_review(record: Any) -> Optional[str]:
    from .youtube_adapter import short_review_refusal

    return short_review_refusal(record)


def _serialize(raw: Any, original: str) -> str:
    """``raw`` in the sidecar's own format, so nothing but the changed values moves."""
    text = json.dumps(raw, sort_keys=True, indent=2, ensure_ascii=original.isascii())
    return text + "\n" if original.endswith("\n") else text


def _retitle_short(
    short: Dict[str, Any], queued: Dict[str, List[int]]
) -> Tuple[List[Tuple[str, str, str, str, LeadFix]], List[Unrepaired]]:
    """Re-title ``short``'s place-only leads on the platforms in ``queued``, in place.
    Returns ``([(payload, key, before, after, fix)], unrepaired)``."""
    from ..reel_title import caption_lead, is_reel, lead_problem, record_places

    if not is_reel(short):
        return [], []
    item = f"{short.get('project_name')}#{short.get('short_index')}"
    places = record_places(short)
    payloads = short.get("payloads") if isinstance(short.get("payloads"), dict) else {}
    changes, unrepaired = [], []
    for platform, name, payload, key, whole in _FIELDS:
        target = payloads.get(payload)
        text = target.get(key) if isinstance(target, dict) else None
        if platform not in queued or not isinstance(text, str):
            continue
        lead = text if whole else caption_lead(text)
        if lead_problem(lead, places, where=name) is None:
            continue
        new_lead = retitle(lead, places, max_len=_YOUTUBE_TITLE_MAX if whole else None)
        if new_lead is None or lead_problem(new_lead, places, where=name) is not None:
            unrepaired.append(
                Unrepaired(f"{item} {name}", "no place in its lead to name the drive by")
            )
            continue
        after = new_lead if whole else text.replace(lead, new_lead, 1)
        target[key] = after
        fix = LeadFix(item, name, lead, new_lead, tuple(queued[platform]))
        changes.append((target, key, text, after, fix))
    return changes, unrepaired


def repair_sidecar(
    path: Path,
    queued: Dict[Tuple[str, int], Dict[str, List[int]]],
    *,
    apply: bool,
    review: Review,
) -> Tuple[List[LeadFix], List[Unrepaired]]:
    """Re-title one sidecar's queued reels. ``queued`` maps ``(project, short_index)`` to
    ``{platform: [non-terminal delivery ids]}``."""
    from .plan_io import load_publish_plan, plan_from_raw

    path = Path(path)
    try:
        before = path.read_bytes()
        original = before.decode("utf-8")
        raw = json.loads(original)
    except (OSError, ValueError) as exc:
        return [], [Unrepaired(str(path), _one_line(f"unreadable: {exc}"))]
    shorts = raw.get("shorts") if isinstance(raw, dict) else None
    if not isinstance(shorts, list) or raw.get("kind") == "publish_preview":
        return [], []
    fixed: List[LeadFix] = []
    unrepaired: List[Unrepaired] = []
    pending = []
    for short in shorts:
        if not isinstance(short, dict):
            continue
        rows = queued.get((short.get("project_name"), short.get("short_index")))
        if not rows:
            continue
        changes, left = _retitle_short(short, rows)
        unrepaired += left
        if changes:
            pending.append((short, changes))
    if not pending:
        return [], unrepaired
    try:
        records = {(r.project_name, r.short_index): r for r in plan_from_raw(raw, path).shorts}
    except Exception as exc:  # noqa: BLE001 -- left as it was; the drain still holds it
        return [], unrepaired + _undo_all(pending, f"not repairable: {_one_line(exc)}")
    for short, changes in pending:
        if not any(fix.field == "YouTube title" for *_, fix in changes):
            fixed += [fix for *_, fix in changes]
            continue
        record = records.get((short.get("project_name"), short.get("short_index")))
        refusal = review(record) if record is not None else "its record can't be read"
        if refusal:
            unrepaired += _undo_all(
                [(short, changes)], f"the YouTube review refuses it: {_one_line(refusal)}"
            )
        else:
            fixed += [fix for *_, fix in changes]
    if not fixed:
        return [], unrepaired
    tmp = path.with_name(path.name + ".lead-repair.tmp")
    try:
        tmp.write_text(_serialize(raw, original), encoding="utf-8")
        load_publish_plan(tmp)  # every plan gate, on exactly the bytes that would land
        if apply:
            if path.read_bytes() != before:
                raise ValueError("the plan changed during the repair")
            os.replace(tmp, path)
    except Exception as exc:  # noqa: BLE001 -- left as it was; the drain still holds it
        reason = f"not repairable: {_one_line(exc)}"
        return [], unrepaired + [Unrepaired(f"{f.item} {f.field}", reason) for f in fixed]
    finally:
        tmp.unlink(missing_ok=True)
    return fixed, unrepaired


def _undo_all(pending, reason: str) -> List[Unrepaired]:
    out = []
    for _short, changes in pending:
        for target, key, before, _after, fix in changes:
            target[key] = before
            out.append(Unrepaired(f"{fix.item} {fix.field}", reason))
    return out


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _record(conn, report: LeadRepairReport, now: str) -> None:
    """ONE summary alert for the pass and one ``response_log`` row; the same summary is
    raised once (its digest is the alert's slot)."""
    from . import queue_time
    from .queue import log_response

    text = report.summary()
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    alert = queue_time.record_alert(
        conn,
        queue_time.LEADS_RETITLED,
        REPAIR_PROJECT,
        text,
        cause="reel_title_place_only",
        now=now,
        slot_at=f"sha256:{digest}",
    )
    if alert is None:
        return
    log_response(
        conn,
        "all",
        "plan_sync",
        0,
        LOG_ACTION,
        "live",
        reason=json.dumps(
            {
                "fixed": [
                    {
                        "item": f.item,
                        "field": f.field,
                        "old": f.old,
                        "new": f.new,
                        "delivery_ids": list(f.delivery_ids),
                    }
                    for f in report.fixed
                ],
                "unrepaired": [{"where": u.where, "reason": u.reason} for u in report.unrepaired],
            }
        ),
        now=now,
    )


def repair_queue(
    conn, *, apply: bool, now: Optional[str] = None, review: Optional[Review] = None
) -> LeadRepairReport:
    """Re-title every place-only lead of a reel a non-terminal, non-shadow delivery will
    post (recovery rows and asset reels included). Without ``apply`` nothing is written and
    no alert is raised: the report says what an apply would do."""
    from .queue import TERMINAL_STATUSES

    now = now or _now()
    review = review or _default_review
    terminal = ", ".join("?" for _ in TERMINAL_STATUSES)
    rows = conn.execute(
        "SELECT id, project_name, short_index, platform, sidecar_path FROM deliveries "  # noqa: S608
        f"WHERE shadow = 0 AND sidecar_path IS NOT NULL AND status NOT IN ({terminal}) "
        "ORDER BY id",
        TERMINAL_STATUSES,
    ).fetchall()
    by_path: Dict[str, Dict[Tuple[str, int], Dict[str, List[int]]]] = {}
    for row in rows:
        short = by_path.setdefault(row["sidecar_path"], {}).setdefault(
            (row["project_name"], row["short_index"]), {}
        )
        short.setdefault(row["platform"], []).append(row["id"])
    report = LeadRepairReport()
    for path, queued in by_path.items():
        if not Path(path).is_file():
            continue  # a drive offline: the loader's TransientMediaError, not ours
        fixed, unrepaired = repair_sidecar(Path(path), queued, apply=apply, review=review)
        report.fixed += fixed
        report.unrepaired += [u for u in unrepaired if "unreadable" not in u.reason]
    if apply and (report.fixed or report.unrepaired):
        _record(conn, report, now)
    return report


#: ``reason`` of a live-retitle worklist row; ``tools/retitle_apply.py`` refuses such a row
#: whose suggested title still names only a place.
PLACE_ONLY_REASON = "place-only-lead"
INSTAGRAM_UNSUPPORTED = "instagram: caption edit not supported"


@dataclass
class LiveLeadReport:
    """``rows`` are ``retitle_worklist.FIELDNAMES`` dicts; ``unfixable`` and ``instagram``
    name what no row could be made for, and why."""

    rows: List[Dict[str, str]] = field(default_factory=list)
    unfixable: List[Unrepaired] = field(default_factory=list)
    instagram: List[Unrepaired] = field(default_factory=list)


def _clip_evidence(short: Dict[str, Any]) -> str:
    """The Short's own GPS region votes as a ``LocationEvidence`` record (JSON), the form
    ``retitle_apply.evidence_issues`` reads."""
    from ..pipeline.location_evidence import LocationEvidence, PlaceEvidence, _evidence_id
    from .clip_place_evidence import _OUTER_COMMA

    segment = f"{short.get('project_name')}-short{int(short.get('short_index') or 0):03d}"
    source = "clip_gps_vote"
    places = []
    for label in short.get("sampled_regions") or ():
        county, state = (_OUTER_COMMA.split(str(label), maxsplit=1) + [""])[:2]
        county, state = county.strip(), state.strip()
        if county:
            places.append(
                PlaceEvidence(
                    name=county,
                    county=county,
                    state=state or None,
                    scope="in",
                    method=source,
                    provenance="publish_plan.sampled_regions",
                    segment_id=segment,
                    evidence_id=_evidence_id(segment, county, county, state, source),
                )
            )
    record = LocationEvidence(segment, "publish_plan.sampled_regions", source, places)
    return json.dumps(record.to_dict(), sort_keys=True)


def _feature_title(title: str, places: List[str], feature: str) -> str:
    """``title`` with its place line made "<feature>, <place>" (never a drive lead)."""
    from ..pipeline.text_format import split_trailing_hashtags
    from ..reel_title import feature_lead

    match = _place_match(title, places, bare_ok=True)
    if match is not None:
        start, end = match.span()
    else:
        body = split_trailing_hashtags(title)[0]
        place = body.strip()
        start = title.find(place)
        end = start + len(place)
    return title[:start] + feature_lead(feature, title[start:end]) + title[end:]


def _live_short(raw: Any, project: str, index: int) -> Optional[Dict[str, Any]]:
    shorts = raw.get("shorts") if isinstance(raw, dict) else None
    for short in shorts if isinstance(shorts, list) else ():
        if (
            isinstance(short, dict)
            and short.get("project_name") == project
            and short.get("short_index") == index
        ):
            return short
    return None


def live_lead_worklist(
    conn,
    *,
    notes: Optional[Dict[str, Any]] = None,
    review: Optional[Review] = None,
) -> LiveLeadReport:
    """A ``retitle_apply`` worklist for every PUBLISHED YouTube reel whose live title names
    only a place (:func:`reel_title.lead_problem`). Read-only: nothing is written, no
    platform is called; ``retitle_apply`` makes the audited live change.

    A drive Short's place is replaced by the drive lead (:func:`retitle`). An asset or day
    reel never gets one ("Driving through" would be false): its feature comes from
    ``notes`` (``{content key: [owner's note, ...]}``) through ``reel_title.choose_feature``;
    with none it is ``unfixable``. A sidecar that can't be read, a title the YouTube
    final-text review refuses and a row with no video id are ``unfixable`` too, named.
    A published Instagram reel with a place-only caption is listed under ``instagram``:
    no caption-edit client exists."""
    from ..reel_title import caption_lead, choose_feature, is_reel, lead_problem, record_places
    from .drive_cadence import _TRIP_PREFIXES
    from .plan_io import plan_from_raw

    review = review or _default_review
    notes = notes or {}
    report = LiveLeadReport()
    cache: Dict[str, Any] = {}
    seen: set = set()

    def load(path: str):
        if path not in cache:
            try:
                raw = json.loads(Path(path).read_text(encoding="utf-8"))
                cache[path] = (raw, None)
            except (OSError, ValueError) as exc:
                cache[path] = (None, _one_line(f"sidecar unreadable: {exc}"))
        return cache[path]

    rows = conn.execute(
        "SELECT id, project_name, short_index, platform, platform_upload_id, sidecar_path "
        "FROM deliveries WHERE status = 'published' AND shadow = 0 "
        "AND platform IN ('youtube', 'instagram') ORDER BY id"
    ).fetchall()
    for row in rows:
        item = f"{row['project_name']}#{row['short_index']}"
        youtube = row["platform"] == "youtube"
        vid = (row["platform_upload_id"] or "").strip()
        where = f"delivery {row['id']} {item}" + (f" video {vid}" if vid and youtube else "")
        if youtube and vid in seen:
            continue
        raw, error = load(row["sidecar_path"]) if row["sidecar_path"] else (None, "no sidecar path")
        short = _live_short(raw, row["project_name"], row["short_index"]) if raw else None
        if short is None:
            report.unfixable.append(
                Unrepaired(where, error or "sidecar unreadable: short not found")
            )
            continue
        if not is_reel(short):
            continue
        places = record_places(short)
        payloads = short.get("payloads") if isinstance(short.get("payloads"), dict) else {}
        if not youtube:
            text = (payloads.get("instagram") or {}).get("caption")
            lead = caption_lead(text) if isinstance(text, str) else ""
            if lead and lead_problem(lead, places, where="Instagram") is not None:
                report.instagram.append(Unrepaired(where, INSTAGRAM_UNSUPPORTED))
            continue
        title = (payloads.get("youtube") or {}).get("title")
        if not isinstance(title, str) or lead_problem(title, places, where="YouTube title") is None:
            continue
        seen.add(vid)
        if not vid:
            report.unfixable.append(Unrepaired(where, "the delivery has no YouTube video id"))
            continue
        if str(row["project_name"]).startswith(_TRIP_PREFIXES):
            wanted = notes.get(row["project_name"]) or ()
            found = choose_feature(
                notes=[wanted] if isinstance(wanted, str) else wanted, places=places
            )
            new = _feature_title(title, places, found.text) if found else None
            if new is None:
                report.unfixable.append(
                    Unrepaired(
                        where,
                        "no feature to name: no owner notes for this reel "
                        "(an asset or day reel is not a drive, so no drive lead)",
                    )
                )
                continue
        else:
            new = retitle(title, places, max_len=_YOUTUBE_TITLE_MAX)
            if new is None:
                why = (
                    f"the drive lead puts its words past {_YOUTUBE_TITLE_MAX} characters"
                    if retitle(title, places)
                    else "no place in its title to name the drive by"
                )
                report.unfixable.append(Unrepaired(where, why))
                continue
        if lead_problem(new, places, where="YouTube title") is not None:
            report.unfixable.append(
                Unrepaired(where, f"the new title {new!r} still names only a place")
            )
            continue
        try:
            plan = plan_from_raw(raw, Path(row["sidecar_path"]))
            record = next(
                r
                for r in plan.shorts
                if (r.project_name, r.short_index) == (row["project_name"], row["short_index"])
            )
            youtube_payload = dataclasses.replace(record.payloads.youtube, title=new)
            payloads_new = dataclasses.replace(record.payloads, youtube=youtube_payload)
            refusal = review(dataclasses.replace(record, payloads=payloads_new))
        except (ValueError, KeyError, StopIteration, TypeError) as exc:
            refusal = f"its plan can't be loaded for the review: {_one_line(exc)}"
        if refusal:
            report.unfixable.append(
                Unrepaired(where, f"the YouTube review refuses {new!r}: {_one_line(refusal)}")
            )
            continue
        report.rows.append(
            {
                "video_id": vid,
                "current_title": title,
                "reason": PLACE_ONLY_REASON,
                "suggested_title": new,
                "platform": "youtube",
                "location_evidence": _clip_evidence(short),
                # the hashtag gate's reference: the uploaded description is one line
                # with no tags (youtube_adapter._place_line), the plan's has them
                "plan_description": (payloads.get("youtube") or {}).get("description") or "",
            }
        )
    return report
