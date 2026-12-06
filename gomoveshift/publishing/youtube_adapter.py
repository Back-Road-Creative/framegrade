"""YouTube Shorts publishing adapter. See ``docs/social-publishing-youtube.md``.
Orchestrates ``YouTubeUploader`` only — never re-implements its upload/retry/token/quota handling.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from seo_manager.analytics.final_text_surfaces import compose_description

from ..operator_hold import PublishHeldError
from ..pipeline import playlist_registry
from ..pipeline.drive_phases import youtube_uploader as youtube_uploader_module
from ..pipeline.drive_phases.youtube_uploader import YouTubeUploader, youtube_auth_refused
from ..pipeline.exceptions import YouTubeQuotaError
from ..pipeline.final_text_record import (
    GMS_TEXT_POLICY,
    FinalTextReviewError,
    PublicationGateError,
    check_final_text,
)
from ..pipeline.location_evidence import _evidence_id
from ..pipeline.playlist_resolver import resolve_playlist, short_region
from ..pipeline.title_decision import decide_title, short_place_facts
from . import youtube_distinct
from .asset_plan import review_hash
from .clip_place_evidence import clip_places as _clip_places
from .clip_place_evidence import clip_towns as _clip_towns
from .models import ShortPublishRecord, YouTubePayload
from .queue import NEXT_ATTEMPT_PLATFORM_DEFERRAL as PLATFORM_DEFERRAL
from .queue import PUBLISHED_AT_PLATFORM_CONFIRMED as PLATFORM_CONFIRMED
from .queue import PUBLISHED_AT_PLATFORM_SCHEDULED as PLATFORM_SCHEDULED
from .queue import (
    acquire_lease,
    find_delivery,
    mark_missing_remote,
    mark_remote_checked,
    pause_for_auth,
    record_live_publish,
    transition,
)
from .short_title_review import backed_title_detail, backed_title_stamp, short_text_policy
from .youtube_uploads_listing import list_uploads

logger = logging.getLogger(__name__)

PLATFORM = "youtube"
STATUS_QUEUED, STATUS_SUBMITTING, STATUS_UPLOADED = "queued", "submitting", "uploaded"
STATUS_PUBLISHED, STATUS_DEFERRED = "published", "deferred"
STATUS_RETRY_WAIT = "retry_wait"

# Ceiling on a single insert attempt's worker lease — generous for a
# resumable upload; a worker that dies mid-attempt frees this window for
# another worker (or this one, on retry) to reclaim.
LEASE_SEC = 900

#: A slot nearer than one insert's lease ceiling could pass while the upload is
#: still in flight, so such a Short goes up public instead of scheduled.
_SCHEDULE_MIN_LEAD = timedelta(seconds=LEASE_SEC)

#: How long after its go-public time a ``platform_scheduled`` Short may still
#: read not-public before ``confirm_scheduled_live`` raises an incident: room for
#: YouTube's processing of a fresh upload, short enough to be seen the same day.
NOT_PUBLIC_GRACE = timedelta(hours=1)
NOT_PUBLIC_KIND = "youtube_not_public_after_slot"

# Bound on the channel-scan fallback (see ``_find_existing_upload``): only
# uploads made since the row was FIRST submitted (less this allowance for the
# gap between our clock and YouTube's) are candidates, and at most this many
# of the channel's most recent uploads are inspected.
_ADOPT_CLOCK_SKEW = timedelta(minutes=5)
_ADOPT_SCAN_LIMIT = 100  # explicit bound passed to the shared lister

# U-R1: after a fresh insert, ``videos.list`` must return the new id before
# the row is written ``published``. An empty answer is looked at once more
# after this pause (the insert's own response just named the id), never in a
# loop; empty twice is ``missing_remote``. Module-level so tests skip it.
VERIFY_RECHECK_SEC = 10
_sleep = time.sleep

#: ``recheck_published_videos``: each published row is looked up at most once per
#: ``RECHECK_INTERVAL``, ``RECHECK_BATCH`` ids per ``videos.list`` call (the API's
#: own cap for ``id=``), one call per pass, least recently checked first.
RECHECK_INTERVAL = timedelta(hours=24)
RECHECK_BATCH = 50
MISSING_VIDEO_KIND = "youtube_video_missing"


#: The one surface a Short's review covers: the title as published.
SHORT_SURFACE = "short_title"
_ROAD_SOURCE = "clip_gps_road"


def _digest(prefix: str, payload) -> str:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return prefix + hashlib.sha256(body.encode("utf-8")).hexdigest()


def _clip_roads(record: ShortPublishRecord, segment_id: str) -> list[dict]:
    """The clip's own GPS road names as ``kind=road`` evidence. A clip
    with no GPS road yields none, so no road tag can be reviewed for it."""
    return [
        {
            "evidence_id": _evidence_id(segment_id, road, road, "", _ROAD_SOURCE),
            "kind": "road",
            "value": road,
            "source": _ROAD_SOURCE,
        }
        for road in dict.fromkeys(r.strip() for r in record.sampled_roads if r.strip())
    ]


_PARENT_SURFACE = "description.short"
_PARENT_TEMPLATE = "description.short.parent"
_PARENT_SOURCE = "upload_record"


def _parent_entry(record: ShortPublishRecord):
    """``(entry, evidence item)`` linking the Short to its parent drive, or ``None``.

    No link when the record has no usable parent id (empty, or a preview
    placeholder that is not an 11-character YouTube id), or when the Short goes
    public before its parent does. The label is always ``Full drive``: the
    record carries no measured trim ratio for the parent, so "Highlights reel"
    cannot be claimed."""
    from seo_manager.analytics.final_text_params import valid_video_id
    from seo_manager.analytics.final_text_surfaces import ParamBlock, build_visible

    from .first_comment import parent_is_public_at

    parent = (record.parent_lf_video_id or "").strip()
    if not valid_video_id(parent):
        return None
    if not parent_is_public_at(record.schedule.scheduled_at_utc, record.parent_lf_publish_at):
        return None
    evidence_id = f"parent-video-{parent}"
    item = {
        "evidence_id": evidence_id,
        "kind": "parent_video",
        "value": parent,
        "source": _PARENT_SOURCE,
    }
    block = ParamBlock(
        _PARENT_SURFACE,
        _PARENT_TEMPLATE,
        {"label": "Full drive", "url": evidence_id},
        {evidence_id: parent},
    )
    return build_visible([block])[0], item


def _place_line(place: str, title: str, recording_date: str) -> str:
    """``Drive through <place>``, plus the title's backed stamp and detail on a
    stamped title.

    Every Short of one drive that names one place sent the same description; the
    stamp (the Short's day and its place in that drive's day) is the record's own
    fact that tells them apart, and the title's review already backs its words.
    Two drives filmed on one day number their Shorts apart, so both have a
    "Sep 19, 1st stretch"; the title's other backed words ("38 seconds", "on a
    Friday") follow the stamp, so the description differs whenever the title does
    (Old Head and Clonakilty, County Cork, refused 2026-12-03)."""
    stamp = backed_title_stamp(title, recording_date)
    if not stamp:
        return f"Drive through {place}"
    line = f"Drive through {place}, {stamp}"
    detail = backed_title_detail(title, recording_date)
    return f"{line}, {detail}" if detail else line


def _short_text_entries(
    record: ShortPublishRecord, places: list, roads: list, named, segment_places: list
) -> list:
    """The Short's description (one place_line) and tag entries for the review.

    Waypost reviews a description only as filler words plus cited places, so
    the Short sends this one line, not the generated prose. A Short whose parent
    drive is public by the time the Short is (see ``_parent_entry``) ends it with
    one ``Full drive: <link>`` block, appended last by ``build_short_final_text_review``.

    A tag is reviewable only as an exact Waypost tag template or as a name of
    one of the clip's own GPS places or GPS roads; any other tag refuses the Short
    (``tag_unreviewable:<tag>``): no silent drop, no bypass."""
    from seo_manager.analytics.final_text_surfaces import all_templates

    payload = record.payloads.youtube
    if not named:
        raise FinalTextReviewError(
            record.short_index,
            ["description_no_clip_place"],
            "the Short's title names no clip place for its description to cite",
        )
    entries = [
        {
            "surface": "description",
            "kind": "place_line",
            "text": _place_line(named["value"], payload.title, record.recording_date),
            "evidence_ids": [named["evidence_id"]],
            "scope": "segment",
            "segment_places": segment_places,
        }
    ]
    templates = {text: tid for tid, text in all_templates().items() if tid.startswith("tag.")}
    by_place = {p["value"]: p for p in [*places, *roads]}
    for i, tag in enumerate(payload.tags):
        entry = {"surface": f"tags.{i}", "kind": "tag", "text": tag}
        if tag in templates:
            entry.update(evidence_ids=[], template_id=templates[tag])
        elif tag in by_place:
            entry.update(evidence_ids=[by_place[tag]["evidence_id"]])
        else:
            raise FinalTextReviewError(
                record.short_index,
                [f"tag_unreviewable:{tag}"],
                f"Short tag {tag!r} is neither a Waypost tag template nor a clip place or road",
            )
        entries.append(entry)
    return entries


def _bracket_backed(record: ShortPublishRecord) -> bool:
    """A GPS-less Short whose one region vote is exactly the label of its valid
    bracket-route record and which has no route record: the bracket record is its
    place evidence, so the route-record place gate has nothing to measure."""
    from ..pipeline.bracket_route import bracket_record_valid

    if record.route_record or not bracket_record_valid(record.bracket_route):
        return False
    label = str(record.bracket_route["label"]).strip()
    return [r.strip() for r in record.sampled_regions] == [label]


def short_final_text_context(record: ShortPublishRecord) -> dict:
    """What the Short will send, recomputed from ``record`` now (never read from a
    review), for :func:`check_final_text`. Refuses a Short with no description."""
    payload = record.payloads.youtube
    idx = record.short_index
    if payload is None:
        raise ValueError(f"short_index={idx} carries no YouTube payload")
    if not (payload.description or "").strip():
        raise FinalTextReviewError(idx, ["description_missing"], "the Short has no description")
    segment = f"{record.project_name}-short{idx:03d}"
    decision = decide_title("short", payload.title, None, suffix="")
    return {
        "lf_index": idx,
        "visible": {SHORT_SURFACE: payload.title},
        # A Short's review covers its title only: no drive description layout.
        "description_layout": None,
        # Zero tolerance: this GPS-bearing Short's title, description and tags are
        # checked against its measured route; none persisted = unverifiable, refused.
        "route_record": record.route_record,
        "place_record_required": not _bracket_backed(record),
        "source_fingerprint": _digest("src-", [record.media.sha256]),
        "plan_fingerprint": _digest(
            "plan-",
            [
                segment,
                round(float(record.media.duration_seconds), 3),
                sorted(record.sampled_regions),
                sorted(record.sampled_roads),
            ],
        ),
        "policy_version": str(decision["policy_version"]),
        # The words the record backs in this Short's own title; ``check_final_text``
        # verifies the review against this same policy.
        "text_policy": short_text_policy(record),
    }


def build_short_final_text_review(record: ShortPublishRecord) -> dict:
    """Waypost's review of the Short's title, description and tags against its own
    clip's GPS votes.

    The place the title names must be one of the clip's region votes, or a town
    its route record measured for every retained second; a title
    naming anything else, or no place, comes back not ``agree``. The approval
    marker is the plan's ``reviewed_plan_hash``; a plan written without one (every
    plan before the builder filled it) is marked with the content hash of what the
    Short sends -- title, description, tags and media -- the same hash the asset
    door's ``--confirm`` binds, so the marker always names exactly this text."""
    from seo_manager.analytics.final_text_review import (
        RECORD_VERSION,
        review_final_text,
        review_to_dict,
    )

    context = short_final_text_context(record)
    payload = record.payloads.youtube
    segment = f"{record.project_name}-short{record.short_index:03d}"
    votes = _clip_places(record, segment)
    measured_towns = _clip_towns(record)
    places = votes + measured_towns
    roads = _clip_roads(record, segment)
    towns = {t["value"]: t["evidence_id"] for t in measured_towns}
    named = next(
        (
            p
            for p in places
            if p["value"].lower() in payload.title.lower()
            and short_place_facts(
                payload.title, p["value"], record.sampled_regions, segment_id=segment, towns=towns
            )
        ),
        None,
    )
    # A title naming a town held for every retained second names the clip's
    # place; the county votes are the same seconds, coarser. Otherwise the text
    # must name every region vote, as before.
    segment_places = [p["evidence_id"] for p in ([named] if named in measured_towns else votes)]
    facts = (
        short_place_facts(
            payload.title, named["value"], record.sampled_regions, segment_id=segment, towns=towns
        )
        if named
        else None
    )
    decision = decide_title("short", payload.title, None, suffix="", facts=facts)
    date_id = f"date-{record.recording_date}"
    seconds = float(record.media.duration_seconds)
    approved = {
        "record_version": RECORD_VERSION,
        "approval_hash": record.reviewed_plan_hash
        or review_hash(payload.title, payload.description, payload.tags, record.media.sha256),
        "title": payload.title,
        "recording_date": record.recording_date,
        "date_evidence_id": date_id,
        "source_fingerprint": context["source_fingerprint"],
        "plan_fingerprint": context["plan_fingerprint"],
        "route_places": [
            {
                "evidence_id": p["evidence_id"],
                "retained_seconds": seconds,
                "required": seconds >= GMS_TEXT_POLICY.min_place_seconds,
            }
            for p in places
        ],
        "region_claims": [],
        "visible": [
            {
                "surface": SHORT_SURFACE,
                "kind": "place_line",
                "text": payload.title,
                "evidence_ids": [named["evidence_id"]] if named else [],
                "scope": "segment",
                "segment_places": segment_places,
            },
            *_short_text_entries(record, places, roads, named, segment_places),
        ],
    }
    parent = _parent_entry(record)
    if parent is not None:
        # Last description entry: Waypost refuses a parent link anywhere else.
        visible = approved["visible"]
        last = max(i for i, e in enumerate(visible) if e["surface"].startswith("description"))
        visible.insert(last + 1, parent[0])
    # Road evidence backs a tag only: Waypost's route holds locations alone.
    evidence = (
        places
        + roads
        + [
            {
                "evidence_id": date_id,
                "kind": "date",
                "value": record.recording_date,
                "source": "recording_date",
            }
        ]
    )
    if parent is not None:
        evidence = evidence + [parent[1]]
    review = review_final_text(approved, decision, evidence, context["text_policy"])
    return review_to_dict(review)


def short_review_refusal(record: ShortPublishRecord) -> Optional[str]:
    """Why the Short as it would be sent now is refused, or ``None`` when its
    final-text review agrees. The review ``publish`` runs, minus the upload: no
    lease, no queue write, no network. A GPS-less Short has no review to refuse."""
    if not record.sampled_regions:
        return None
    try:
        review = build_short_final_text_review(record)
        check_final_text(
            review,
            short_final_text_context(record),
            record.payloads.youtube.title,
            description=compose_description(review["surfaces"]),
            tags=list(record.payloads.youtube.tags),
        )
    except FinalTextReviewError as exc:
        return str(exc).partition("; next:")[0]
    return None


class AmbiguousUploadMatchError(RuntimeError):
    """Two or more recent channel uploads match a retrying short by title
    and recency — adopting either risks stealing the wrong video. A human
    must resolve this; a duplicate is a lesser evil than a wrong adoption."""


@dataclass(frozen=True, slots=True)
class ShortsPublishResult:
    video_id: str
    playlist_id: Optional[str]
    deferred: bool = False
    #: Parked at ``needs_operator``: its text is near-identical to a post already
    #: on the channel (``youtube_distinct``); nothing was uploaded.
    held: bool = False
    #: U-R1: the insert returned an id YouTube then did not list -- the row
    #: is ``missing_remote``, not ``published``.
    missing_remote: bool = False


def live_publish_time(item: Dict[str, Any]) -> Optional[str]:
    """The time a ``videos.list`` item (``part=status,snippet``) went public, else ``None``.

    Only ``status.privacyStatus == "public"`` proves the video is live; while it
    is still ``private`` with a ``publishAt``, ``snippet.publishedAt`` is the
    upload moment and must not be mistaken for go-public. Pure: no network."""
    if (item.get("status") or {}).get("privacyStatus") != "public":
        return None
    published = (item.get("snippet") or {}).get("publishedAt")
    if not published:
        return None
    try:
        parsed = datetime.fromisoformat(str(published).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc).isoformat()


def short_playlist_metadata(record: ShortPublishRecord, country: str) -> dict:
    """What the playlist layers read for a Short: format, country, its place
    labels (county) and the measured filmed-on day (trip)."""
    metadata: dict = {"format": "shorts", "region": country}
    if record.sampled_regions:
        metadata["location"] = record.sampled_regions[0]
        metadata["places"] = list(record.sampled_regions)
    if (record.recording_date or "").strip():
        metadata["recording_date"] = record.recording_date.strip()
    return metadata


def upload_schedule(
    slot: Optional[datetime], now: Optional[datetime] = None
) -> tuple[Optional[datetime], str]:
    """``(publish_at, privacy)`` for the insert of a Short whose slot is ``slot``.

    The drain releases a row only once its slot has arrived
    (``dispatch._select_due``), so a drained Short's slot is now or past. A past
    ``publishAt`` is never sent: the API reference says one publishes at once,
    but that is untested here. A slot less than ``_SCHEDULE_MIN_LEAD`` ahead
    goes up ``public`` with no ``publishAt``, the documented ``videos.insert``
    form; a later slot stays a private upload with ``publishAt``. A Short with
    no slot stays private with no ``publishAt``, as it always has: nothing says
    when it may go public."""
    if slot is None:
        return None, "private"
    now = now or datetime.now(timezone.utc)
    if slot - now < _SCHEDULE_MIN_LEAD:
        return None, "public"
    return slot, "private"


def _quota_error(exc: BaseException) -> Optional[YouTubeQuotaError]:
    """``exc`` as a ``YouTubeQuotaError`` when it is a read's quota-class refusal
    (the reasons the uploader's insert path recognises, ``QUOTA_REASONS``), else
    ``None``. Lets a spent quota on a ``videos.list`` wait as throttled, as an
    insert's does, instead of spending the row's attempts."""
    status = getattr(getattr(exc, "resp", None), "status", None)
    if status not in (400, 403):
        return None
    reason = youtube_uploader_module._extract_quota_reason(exc)
    return YouTubeQuotaError(reason=reason, status_code=status, http_error=exc) if reason else None


def _not_public_incident(row, privacy: str, now: str, incidents_dir: Optional[Path]) -> None:
    """Open (once) or, with ``privacy`` ``None``, resolve the row's
    ``youtube_not_public_after_slot`` incident. Never fatal."""
    from ..health.store import (  # lazy: health imports the pipeline
        default_data_root,
        default_incidents_dir,
        new_incident,
        safe_name,
        write_row,
    )

    key = f"{NOT_PUBLIC_KIND}:{row['id']}"
    directory = incidents_dir or default_incidents_dir(default_data_root())
    path = directory / f"{safe_name(key)}.json"
    try:
        existing = json.loads(path.read_text()) if path.is_file() else None
        is_open = existing is not None and existing.get("resolved_at") is None
        if privacy is None:
            if is_open:
                existing["resolved_at"] = now
                write_row(directory, existing)
            return
        if is_open:
            return
        write_row(
            directory,
            new_incident(
                NOT_PUBLIC_KIND,
                key,
                path.name,
                now,
                delivery_id=row["id"],
                platform=PLATFORM,
                video_id=row["platform_upload_id"],
                detail=(
                    f"youtube#{row['id']} video {row['platform_upload_id']} is still "
                    f"{privacy} after its {row['platform_published_at']} go-public time"
                ),
            ),
        )
    except (OSError, ValueError):
        logger.exception("could not write not-public incident for delivery %s", row["id"])


def confirm_scheduled_live(
    conn, service, now: Optional[str] = None, *, incidents_dir: Optional[Path] = None
) -> int:
    """Replace the scheduled slot with the confirmed go-public time on every
    YouTube row still ``platform_scheduled`` whose slot has passed.

    One ``videos.list`` per row through the caller's ``service``; a lookup that
    raises or a video not yet public leaves the row on its scheduled source. A
    video still not public ``NOT_PUBLIC_GRACE`` after its slot raises one
    ``youtube_not_public_after_slot`` health incident (resolved once it is
    confirmed live): a Short marked published must not sit private unseen.
    A video the channel does not return is looked up once more after
    ``VERIFY_RECHECK_SEC``; absent twice, the row is ``missing_remote`` with a
    health incident (``_mark_gone``) instead of staying ``published`` unseen.
    Returns how many rows were confirmed."""
    now = now or datetime.now(timezone.utc).isoformat()
    rows = conn.execute(
        "SELECT id, platform_upload_id, platform_published_at FROM deliveries "
        "WHERE platform='youtube' AND status='published' AND published_at_source=? "
        "AND platform_upload_id IS NOT NULL AND platform_published_at <= ? ORDER BY id",
        (PLATFORM_SCHEDULED, now),
    ).fetchall()
    confirmed = 0
    for row in rows:
        video_id = row["platform_upload_id"]
        try:
            items = _listed(service, [video_id], part="status,snippet")
            if not items:
                _sleep(VERIFY_RECHECK_SEC)
                if not _listed(service, [video_id]):
                    _mark_gone(conn, row["id"], video_id, "confirm_scheduled_live", now)
                    continue
        except Exception as exc:  # noqa: BLE001 -- unknown is not live; the next pass asks again
            if youtube_auth_refused(exc):
                pause_for_auth(conn, "youtube", exc)  # every row's lookup would fail alike
                logger.warning("live check: YouTube paused, access token refused")
                break
            logger.exception("live check failed for video_id=%s", video_id)
            continue
        mark_remote_checked(conn, [row["id"]], now)
        live_at = live_publish_time(items[0]) if items else None
        if live_at and record_live_publish(conn, row["id"], live_at, now=now):
            confirmed += 1
            _not_public_incident(row, None, now, incidents_dir)
            continue
        privacy = (items[0].get("status") or {}).get("privacyStatus") if items else None
        if items and privacy != "public":
            slot = datetime.fromisoformat(row["platform_published_at"])
            slot = slot if slot.tzinfo else slot.replace(tzinfo=timezone.utc)
            if datetime.fromisoformat(now) - slot > NOT_PUBLIC_GRACE:
                _not_public_incident(row, privacy or "unknown", now, incidents_dir)
    return confirmed


def recheck_published_videos(conn, service, now: Optional[str] = None) -> int:
    """Look up, on a slow rotation, whether the channel still returns every
    ``published`` or ``uploaded`` YouTube row's video; return how many rows went
    ``missing_remote``.

    Nothing else ever looked again once a row was ``published``: a video deleted or
    removed afterwards stayed ``published`` until someone ran
    ``queue mark-missing-remote`` by hand. An ``uploaded`` row (its id recorded, the
    playlist step still owed) is checked the same way: its resume skips the
    post-insert lookup, so a video gone while the row waited was never noticed and
    every resume retried the playlist insert on it. A row whose lease is still live
    is skipped: its worker is between the insert and its own lookup. One ``videos.list`` of up to
    ``RECHECK_BATCH`` ids per pass, for rows not seen within ``RECHECK_INTERVAL``.
    An id absent from it is looked up again after ``VERIFY_RECHECK_SEC``; absent
    twice, its rows move to ``missing_remote`` with a health incident. A lookup that
    raises proves nothing: the rows are left as they were and asked about next pass."""
    now = now or datetime.now(timezone.utc).isoformat()
    cutoff = (datetime.fromisoformat(now) - RECHECK_INTERVAL).isoformat()
    rows = conn.execute(
        "SELECT id, platform_upload_id FROM deliveries WHERE platform='youtube' "
        "AND status IN ('published', 'uploaded') AND platform_upload_id IS NOT NULL "
        "AND (lease_owner IS NULL OR lease_expires_at IS NULL OR lease_expires_at <= ?) "
        "AND (remote_checked_at IS NULL OR remote_checked_at <= ?) "
        "ORDER BY remote_checked_at IS NOT NULL, remote_checked_at, id LIMIT ?",
        (now, cutoff, RECHECK_BATCH),
    ).fetchall()
    by_video: Dict[str, List[int]] = {}
    for row in rows:
        by_video.setdefault(row["platform_upload_id"], []).append(int(row["id"]))
    if not by_video:
        return 0
    try:
        present = {item.get("id") for item in _listed(service, list(by_video))}
        absent = [vid for vid in by_video if vid not in present]
        if absent:
            _sleep(VERIFY_RECHECK_SEC)
            present |= {item.get("id") for item in _listed(service, absent)}
    except Exception as exc:  # noqa: BLE001 -- unknown is not missing; the next pass asks again
        if youtube_auth_refused(exc):
            pause_for_auth(conn, "youtube", exc)
            logger.warning("published-video recheck: YouTube paused, access token refused")
            return 0
        logger.exception("published-video recheck failed for %d ids", len(by_video))
        return 0
    mark_remote_checked(conn, [i for vid in present if vid in by_video for i in by_video[vid]], now)
    gone = 0
    for vid in by_video:
        if vid not in present:
            for delivery_id in by_video[vid]:
                gone += _mark_gone(conn, delivery_id, vid, "recheck_published_videos", now)
    return gone


def _listed(service, video_ids: List[str], part: str = "status") -> List[Dict[str, Any]]:
    resp = service.videos().list(part=part, id=",".join(video_ids)).execute()
    return list(resp.get("items") or [])


def _mark_gone(conn, delivery_id: int, video_id: str, source: str, now: str) -> bool:
    """``missing_remote`` (``queue.mark_missing_remote``) plus one open
    ``youtube_video_missing`` health incident; a failed incident write never
    undoes the mark."""
    if not mark_missing_remote(
        conn, delivery_id, evidence={"source": source, "lookups": 2}, now=now
    ):
        return False
    logger.error(
        "delivery %s: YouTube returns no video %s; now missing_remote", delivery_id, video_id
    )
    from ..health.store import (  # lazy: health imports the pipeline
        default_data_root,
        default_incidents_dir,
        new_incident,
        safe_name,
        write_row,
    )

    row = conn.execute(
        "SELECT project_name, short_index FROM deliveries WHERE id=?", (delivery_id,)
    ).fetchone()
    key = f"{MISSING_VIDEO_KIND}:{delivery_id}"
    try:
        write_row(
            default_incidents_dir(default_data_root()),
            new_incident(
                MISSING_VIDEO_KIND,
                key,
                f"{safe_name(key)}.json",
                now,
                delivery_id=delivery_id,
                platform=PLATFORM,
                project=row["project_name"],
                video_id=video_id,
                detail=(
                    f"youtube#{delivery_id} {row['project_name']} short {row['short_index']}: "
                    f"the channel no longer returns video {video_id}; the row is missing_remote. "
                    "Nothing re-uploads it: see `gomoveshift queue recover-terminal`."
                ),
            ),
        )
    except (OSError, ValueError):
        logger.exception("could not write the %s incident", key)
    return True


#: YouTube's quota day starts at midnight Pacific time, not UTC.
_QUOTA_TZ = ZoneInfo("America/Los_Angeles")


def _quota_day_start(*, plus_days: int = 0, now: Optional[datetime] = None) -> datetime:
    """Midnight Pacific opening today's (``plus_days`` later's) quota day, in UTC."""
    local = (now or datetime.now(timezone.utc)).astimezone(_QUOTA_TZ)
    day = local.date() + timedelta(days=plus_days)
    return datetime(day.year, day.month, day.day, tzinfo=_QUOTA_TZ).astimezone(timezone.utc)


def _uploads_today(conn, platform: str = PLATFORM, now: Optional[datetime] = None) -> int:
    """Uploads made this quota day, counted by when each got its upload id
    (``uploaded_at``), not when its row was enqueued: a row queued days ahead
    uploads on its slot's day. ``created_at`` stands in for a row older than
    ``uploaded_at``. Read from the queue, so this survives a restart."""
    row = conn.execute(
        "SELECT COUNT(*) FROM deliveries WHERE platform=? "
        "AND platform_upload_id IS NOT NULL AND COALESCE(uploaded_at, created_at) >= ?",
        (platform, _quota_day_start(now=now).isoformat()),
    ).fetchone()
    return int(row[0]) if row is not None else 0


class YouTubeShortsAdapter:
    """Publish a single ``ShortPublishRecord`` short to YouTube."""

    def __init__(self, uploader: YouTubeUploader, config: Any, worker_id: str = "adapter"):
        self._uploader = uploader
        self._config = config
        self._worker_id = worker_id

    def publish(
        self,
        record: ShortPublishRecord,
        *,
        conn,
        delivery_id: int,
        video_path: Path,
        final_text_review: Optional[dict] = None,
    ) -> ShortsPublishResult:
        """Publish one Short. ``final_text_review`` is a review made earlier
        (carried); without one it is built from ``record`` now. Either way the
        context is recomputed from ``record`` now, so a title, evidence or
        media change since the review is refused before the delivery leaves
        ``queued``."""
        payload = record.payloads.youtube
        if payload is None:
            raise ValueError(f"short_index={record.short_index} carries no YouTube payload")

        existing = find_delivery(conn, record.project_name, record.short_index, PLATFORM)
        current_status = existing["status"] if existing else STATUS_QUEUED
        try:
            video_id = (
                self._reconcile(existing, conn=conn, delivery_id=delivery_id, payload=payload)
                if existing
                else None
            )
        except Exception as exc:
            quota = _quota_error(exc)
            if quota is None:
                raise
            raise quota from exc
        # An adopted or reconciled upload was sent by an earlier attempt: its slot.
        go_public_at = record.schedule.scheduled_at_utc

        if not video_id:
            deferred = self._defer_if_over_budget(conn, delivery_id, record, current_status)
            if deferred is not None:
                return deferred
            # Refuse before the lease and the SUBMITTING mark, so a refused
            # Short stays queued instead of reading as an unknown outcome.
            # Publication gate: bind off (or absent) holds the Short here, still queued,
            # so a held insert never reads as an unknown SUBMITTING outcome.
            if not getattr(youtube_uploader_module, "FINAL_TEXT_BIND_ON", False):
                raise PublicationGateError(youtube_uploader_module.PUBLICATION_GATE_MESSAGE)
            # A GPS-less Short (no clip region votes) has no place evidence to
            # review, as a GPS-less LF; every other Short ships only reviewed.
            ft_context = ft_review = None
            description = payload.description
            if record.sampled_regions:
                ft_context = short_final_text_context(record)
                ft_review = final_text_review or build_short_final_text_review(record)
                check_final_text(
                    ft_review,
                    ft_context,
                    payload.title,
                    description=compose_description(ft_review["surfaces"]),
                    tags=list(payload.tags),
                )
            if ft_review is not None:
                # Send the text Waypost reviewed, not a second build of it.
                description = compose_description(ft_review["surfaces"])
            if self._held_as_near_duplicate(conn, delivery_id, record, description):
                return ShortsPublishResult(video_id="", playlist_id=None, held=True)
            # Trip contradictions are refused before the lease and the insert.
            playlist_registry.preflight(
                short_playlist_metadata(record, short_region(record.sampled_regions)),
                self._config,
            )
            lease_expires = (datetime.now(timezone.utc) + timedelta(seconds=LEASE_SEC)).isoformat()
            if not acquire_lease(conn, delivery_id, self._worker_id, lease_expires):
                raise RuntimeError(
                    f"delivery {delivery_id} is leased by another worker — refusing to "
                    "risk a duplicate videos.insert"
                )
            transition(conn, delivery_id, current_status, STATUS_SUBMITTING)
            sent_at = datetime.now(timezone.utc)
            publish_at, privacy = upload_schedule(record.schedule.scheduled_at_utc, sent_at)
            go_public_at = publish_at or (sent_at if privacy == "public" else None)
            try:
                video_id = self._uploader.upload_video(
                    video_path,
                    title=payload.title,
                    description=description,
                    tags=list(payload.tags),
                    category_id=payload.category or "2",
                    publish_at=publish_at,
                    privacy=privacy,
                    # The measured filmed-on date (per_lf_recording_date via the
                    # plan builder), never a file time; blank sends nothing.
                    recording_date=(record.recording_date or "").strip() or None,
                    final_text_review=ft_review,
                    final_text_context=ft_context,
                )
            except YouTubeQuotaError:
                # Retryable, not a failure — the daily quota window resets.
                transition(
                    conn, delivery_id, STATUS_SUBMITTING, STATUS_RETRY_WAIT, error_class="quota"
                )
                raise
            except PublishHeldError:
                # The operator's hold appeared after the drain's check: ``upload_video`` refused
                # before ``videos.insert``, so nothing was sent. The row goes back to where it
                # was, lease released, and the drain counts a hold -- never a failure or attempt.
                transition(
                    conn, delivery_id, STATUS_SUBMITTING, current_status,
                    lease_owner=None, lease_expires_at=None,
                )  # fmt: skip
                raise
            # Any other exception (timeout, lost response, network) leaves the
            # delivery in SUBMITTING — an unknown outcome, never a failure.
            # The next attempt reconciles via ``_reconcile`` before ever
            # retrying ``videos.insert`` (see docs).

            # Persist BEFORE the playlist call —
            # the upload above is irreversible, this is not.
            transition(
                conn, delivery_id, STATUS_SUBMITTING, STATUS_UPLOADED, platform_upload_id=video_id
            )
            if self._channel_lacks(video_id):
                mark_missing_remote(
                    conn,
                    delivery_id,
                    evidence={"source": "post_upload_videos_list", "lookups": 2},
                )
                logger.error(
                    "short video_id=%s: insert succeeded but videos.list returns no such "
                    "video -- delivery %s is missing_remote, not published; never re-uploaded",
                    video_id,
                    delivery_id,
                )
                return ShortsPublishResult(video_id=video_id, playlist_id=None, missing_remote=True)

        try:
            playlist_id = self._assign_playlist(video_id, record)
        except Exception as exc:
            if youtube_auth_refused(exc):
                raise  # the handler pauses YouTube; the row stays ``uploaded`` with its id
            logger.exception(
                "playlist assign failed for video_id=%s — kept; resume retries it", video_id
            )
            return ShortsPublishResult(video_id=video_id, playlist_id=None)

        if playlist_id is None:
            # Country not derivable: no playlist insert was made (see
            # ``_assign_playlist``). Fall through to ``published`` with no
            # ``platform_post_id`` — parking this in ``uploaded`` would make
            # every resume retry the same unresolvable assignment forever.
            logger.warning(
                "short video_id=%s published WITHOUT a playlist: no country derivable from "
                "sampled_regions=%r — left unfiled for the nightly reconciler",
                video_id,
                record.sampled_regions,
            )

        # The insert returning success means YouTube ACCEPTED this video, not
        # that it is live: a scheduled one goes public at ``publishAt``, a
        # public one once processed. Calling that ``platform_confirmed``
        # ("within seconds of the real publish time") overstated the evidence.
        # Record the instant YouTube was told -- the ``publishAt`` handed to
        # ``upload_video``, or the moment a public upload was sent -- so
        # ``confirm_scheduled_live`` checks every Short goes public after it.
        scheduled_at = go_public_at
        fields = {
            "platform_upload_id": video_id,
            "platform_post_id": playlist_id,
            "published_at_source": PLATFORM_SCHEDULED if scheduled_at else PLATFORM_CONFIRMED,
        }
        if scheduled_at:
            fields["platform_published_at"] = scheduled_at.isoformat()
        transition(conn, delivery_id, STATUS_UPLOADED, STATUS_PUBLISHED, **fields)
        return ShortsPublishResult(video_id=video_id, playlist_id=playlist_id)

    def _held_as_near_duplicate(
        self, conn, delivery_id: int, record: ShortPublishRecord, description: str
    ) -> bool:
        """Re-check, right before the insert, that no row already on the channel
        (``youtube_distinct``) carries a near-identical title or description; a
        collision parks this row at ``needs_operator`` with the reason, never uploaded."""
        row = conn.execute(
            "SELECT status, COALESCE(upload_account, destination_account, '') AS account "
            "FROM deliveries WHERE id=?",
            (delivery_id,),
        ).fetchone()
        mine = youtube_distinct.PostText(
            record.project_name, record.short_index, record.payloads.youtube.title, description
        )
        account = row["account"] if row is not None else ""
        others = youtube_distinct.live_texts(conn, account=account, reached_only=True)
        reason = youtube_distinct.find_near_duplicate(mine, others)
        if reason is None:
            return False
        if row is None or not youtube_distinct.hold(conn, delivery_id, row["status"], reason):
            raise RuntimeError(f"delivery {delivery_id} could not be held, not uploaded: {reason}")
        return True

    def _defer_if_over_budget(
        self, conn, delivery_id: int, record: ShortPublishRecord, current_status: str
    ) -> Optional[ShortsPublishResult]:
        budget = getattr(self._config.drive, "youtube_video_insert_daily_uploads", None)
        if not isinstance(budget, int) or _uploads_today(conn) < budget:
            return None
        next_attempt = _quota_day_start(plus_days=1).isoformat()
        transition(
            conn,
            delivery_id,
            current_status,
            STATUS_DEFERRED,
            next_attempt_at=next_attempt,
            next_attempt_reason=PLATFORM_DEFERRAL,
        )
        logger.info("upload budget (%d) reached — deferring to %s", budget, next_attempt)
        return ShortsPublishResult(video_id="", playlist_id=None, deferred=True)

    def _reconcile(
        self, existing: Dict[str, Any], *, conn, delivery_id: int, payload: YouTubePayload
    ) -> Optional[str]:
        """A ``videos.insert`` timeout is an unknown outcome, never a failure.

        Before any new create call, check whether a video_id was already
        persisted for this delivery and confirm with ``videos.list`` that it
        is real. Returns the id to adopt, or ``None`` when nothing was
        created (a fresh insert is permitted).

        ``videos.insert`` has no create-idempotency key: if the insert
        succeeded on YouTube's side but its response was lost before
        anything was persisted, this delivery is stuck in ``submitting``
        with no id to confirm above. In that case — and ONLY in that case,
        never on a first, clean attempt (``queued``, nothing ever
        submitted) — fall back to scanning the channel's recent uploads for
        a video that matches this short and adopt it instead of inserting a
        duplicate."""
        video_id = existing.get("platform_upload_id")
        if video_id:
            service = self._uploader._build_service()
            resp = service.videos().list(part="status,snippet", id=video_id).execute()
            return video_id if resp.get("items") else None

        if existing.get("status") != STATUS_SUBMITTING:
            return None

        adopted = self._find_existing_upload(payload, existing, conn)
        if adopted:
            transition(
                conn, delivery_id, STATUS_SUBMITTING, STATUS_UPLOADED, platform_upload_id=adopted
            )
        return adopted

    def _channel_lacks(self, video_id: str) -> bool:
        """``True`` only when ``videos.list`` twice returns no item for
        ``video_id``. A lookup that raises proves nothing, so it is logged and
        the row publishes; the nightly catalog pass checks it again. A quota
        refusal is raised as ``YouTubeQuotaError`` instead, and a refused token
        (``youtube_auth_refused``) is raised as it is, for the handler to pause
        YouTube: the row stays ``uploaded`` with its id and is verified once the
        quota resets or the platform is resumed."""
        try:
            service = self._uploader._build_service()
            for attempt in range(2):
                if attempt:
                    _sleep(VERIFY_RECHECK_SEC)
                resp = service.videos().list(part="status", id=video_id).execute()
                if resp.get("items"):
                    return False
        except Exception as exc:  # noqa: BLE001 -- unknown is not missing
            if youtube_auth_refused(exc):
                raise
            quota = _quota_error(exc)
            if quota is not None:
                raise quota from exc
            logger.exception("post-upload videos.list failed for video_id=%s", video_id)
            return False
        return True

    def _find_existing_upload(
        self,
        payload: YouTubePayload,
        existing: Optional[Dict[str, Any]] = None,
        conn=None,
        *,
        delivery_id: Optional[int] = None,
    ) -> Optional[str]:
        """Scan the channel's most recent uploads (pattern: see
        ``youtube_uploads_listing.list_uploads``) for a video matching
        ``payload`` by exact title, uploaded since the row was first submitted
        (``first_submitted_at``; ``created_at`` for a row that predates it), so
        a retry hours later still finds its own lost upload. A video another
        queue row already holds as its upload is never a candidate. Read-only;
        costs ``playlistItems.list``/``videos.list`` units (the combined
        10,000/day bucket), never ``videos.insert`` quota. Never called
        outside the lost-response retry path (see ``_reconcile``).

        A video another queue row (any row but ``delivery_id``) already records
        as its upload is that row's, never a candidate: adopting it would leave
        two rows claiming one video and this Short never uploaded."""
        if existing is None:
            existing = dict(
                conn.execute("SELECT * FROM deliveries WHERE id=?", (delivery_id,)).fetchone()
            )
        service = self._uploader._build_service()
        since = existing.get("first_submitted_at") or existing["created_at"]
        cutoff = datetime.fromisoformat(since) - _ADOPT_CLOCK_SKEW
        if cutoff.tzinfo is None:
            cutoff = cutoff.replace(tzinfo=timezone.utc)
        owned = {
            r[0]
            for r in conn.execute(
                "SELECT platform_upload_id FROM deliveries WHERE platform=? AND id<>? "
                "AND platform_upload_id IS NOT NULL",
                (PLATFORM, existing["id"]),
            )
        }
        candidates: List[str] = []
        for upload in list_uploads(service, limit=_ADOPT_SCAN_LIMIT):
            if upload.title != payload.title or not upload.published_at:
                continue
            if upload.video_id in owned:
                logger.warning(
                    "not adopting video_id=%s: another delivery already records it",
                    upload.video_id,
                )
                continue
            try:
                published_dt = datetime.fromisoformat(upload.published_at.replace("Z", "+00:00"))
            except ValueError:
                continue
            if published_dt >= cutoff:
                candidates.append(upload.video_id)

        if len(candidates) > 1:
            raise AmbiguousUploadMatchError(
                f"{len(candidates)} unowned uploads since {since} match "
                f"title={payload.title!r} — refusing to guess which is this short's video"
            )
        return candidates[0] if candidates else None

    def _assign_playlist(self, video_id: str, record: ShortPublishRecord) -> Optional[str]:
        """Assign the short to its country's Shorts playlist; ``None`` when skipped.

        ``sampled_regions`` are PLACE labels ("West Cork", "Exampleton, Tennessee"),
        never a country, so the country is derived (``short_region``) and passed
        as the resolver's ``region``; the place rides along as ``location``.
        A short with no derivable country, or one the config has no Shorts rule
        for, is NOT assigned: filing it under ``youtube_playlists.default``
        ("Unsorted (fallback)") is the defect this guards.
        """
        country = short_region(record.sampled_regions)
        if not country:
            return None
        metadata = short_playlist_metadata(record, country)
        if resolve_playlist(metadata, self._config) == self._config.drive.youtube_playlists.default:
            return None
        return self._uploader.assign_video_to_resolved_playlist(
            video_id, metadata=metadata, config=self._config
        )
