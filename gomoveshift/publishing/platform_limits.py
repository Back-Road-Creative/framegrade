"""What each platform accepts of a reel: one table, one checker.

A post is never attempted on a platform whose length or size limits the file breaks.
The table is read at four points: ``enqueue-asset`` and the day-reel enqueue refuse a
file over any chosen platform's limit before it is queued; every queue pass holds a row
still ``queued`` that is over (:func:`hold_over_limit_rows`); and the dispatch path
checks once more right before the upload (``dispatch_queue.guard_platform_limits``).

Each entry names the page its numbers were read from. Stories are in the table for the
record; no caller enforces them (``story_variant`` speeds a story up to fit).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

_META_REELS = "https://developers.facebook.com/docs/video-api/guides/reels-publishing"
_IG_MEDIA = (
    "https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/"
    "reference/ig-user/media"
)
_YT_SHORTS = "https://support.google.com/youtube/answer/15424877"


@dataclass(frozen=True)
class Limit:
    """One surface's limits (``None`` = the platform states none) and where they came from."""

    platform: str
    kind: str
    label: str
    source: str
    min_seconds: Optional[float] = None
    max_seconds: Optional[float] = None
    max_bytes: Optional[int] = None
    max_bitrate_bps: Optional[int] = None
    min_fps: Optional[float] = None
    max_fps: Optional[float] = None


_MB = 1_000_000
_MBPS = 1_000_000

LIMITS: Dict[Tuple[str, str], Limit] = {
    (lim.platform, lim.kind): lim
    for lim in (
        Limit(
            "facebook", "reel", "Facebook reels",
            f"{_META_REELS} (reel length 3-90 s), read 2026-12-08",
            min_seconds=3, max_seconds=90,
        ),
        Limit(
            "instagram", "reel", "Instagram reels",
            f'{_IG_MEDIA} ("Reel Specifications": 3 s-15 min, 300 MB, 25 Mbps video, '
            "23-60 fps), read 2026-12-08",
            min_seconds=3, max_seconds=900, max_bytes=300 * _MB,
            max_bitrate_bps=25 * _MBPS, min_fps=23, max_fps=60,
        ),
        Limit(
            "instagram", "story", "Instagram stories",
            f'{_IG_MEDIA} ("Story Video Specifications": 3-60 s, 100 MB, 25 Mbps), '
            "read 2026-12-08",
            min_seconds=3, max_seconds=60, max_bytes=100 * _MB, max_bitrate_bps=25 * _MBPS,
        ),
        Limit(
            "facebook", "story", "Facebook stories",
            f"{_META_REELS} (video story up to 60 s), read 2026-12-08",
            max_seconds=60,
        ),
        Limit(
            "youtube", "short", "YouTube Shorts",
            f"{_YT_SHORTS} (a Short is up to 180 s), read 2026-12-08",
            max_seconds=180,
        ),
    )
}  # fmt: skip

#: Which surface a queued video delivery posts to, per platform. TikTok has no entry.
DELIVERY_KIND = {"facebook": "reel", "instagram": "reel", "youtube": "short"}


def limit_for(platform: str, kind: str) -> Optional[Limit]:
    return LIMITS.get((platform, kind))


def violations(
    platform: str,
    kind: str,
    *,
    duration_s: float,
    size_bytes: int,
    bitrate_bps: Optional[float] = None,
    fps: Optional[float] = None,
) -> List[str]:
    """Plain messages, one per limit the file breaks on that surface; ``[]`` when it
    fits or the surface is not in the table. ``bitrate_bps`` and ``fps`` are checked
    only when the caller measured them."""
    lim = limit_for(platform, kind)
    if lim is None:
        return []
    out: List[str] = []
    if lim.max_seconds is not None and duration_s > lim.max_seconds:
        out.append(f"{lim.label} allow {lim.max_seconds:g} s; this is {duration_s:.1f} s")
    if lim.min_seconds is not None and duration_s < lim.min_seconds:
        out.append(f"{lim.label} need at least {lim.min_seconds:g} s; this is {duration_s:.1f} s")
    if lim.max_bytes is not None and size_bytes > lim.max_bytes:
        out.append(
            f"{lim.label} allow {lim.max_bytes / _MB:g} MB; this is {size_bytes / _MB:.1f} MB"
        )
    if lim.max_bitrate_bps is not None and bitrate_bps is not None:
        if bitrate_bps > lim.max_bitrate_bps:
            out.append(
                f"{lim.label} allow {lim.max_bitrate_bps / _MBPS:g} Mbps; "
                f"this is {bitrate_bps / _MBPS:.1f} Mbps"
            )
    if fps is not None:
        if lim.max_fps is not None and fps > lim.max_fps:
            out.append(f"{lim.label} allow {lim.max_fps:g} fps; this is {fps:g} fps")
        if lim.min_fps is not None and fps < lim.min_fps:
            out.append(f"{lim.label} need at least {lim.min_fps:g} fps; this is {fps:g} fps")
    return out


def delivery_violations(platform: str, media: Any) -> List[str]:
    """:func:`violations` for the surface ``platform`` posts a queued video to, from a
    media fingerprint (``duration_seconds``, ``size_bytes``)."""
    kind = DELIVERY_KIND.get(platform)
    if kind is None:
        return []
    return violations(
        platform,
        kind,
        duration_s=float(media.duration_seconds),
        size_bytes=int(media.size_bytes),
    )


def media_violations(platforms: Sequence[str], media: Any) -> List[str]:
    """Every violation on every chosen platform, in platform order."""
    out: List[str] = []
    for platform in platforms:
        out.extend(delivery_violations(platform, media))
    return out


def _is_video(record: Any) -> bool:
    from .models import FORMAT_CAROUSEL, FORMAT_PHOTO

    return record.format not in (FORMAT_PHOTO, FORMAT_CAROUSEL)


def record_violations(platform: str, record: Any) -> List[str]:
    """A publish record's violations on ``platform``; none for a photo or carousel."""
    if not _is_video(record):
        return []
    return delivery_violations(platform, record.media)


def hold_over_limit_rows(
    conn, record_loader: Callable[[str, int], Any], now: str, *, route_note: str = ""
) -> List[str]:
    """One queue pass's look at the rows still ``queued``: a row over its platform's
    limit is parked at ``needs_operator`` (the drain never selects it; a person decides),
    and each item gets ONE ``platform_limit`` alert naming every violation, pushed by
    the pass's alert push. A parked row is no longer ``queued``, so the next pass finds
    nothing to hold and nothing to push. Returns the alert reasons recorded now."""
    from . import day_reel_gate, queue_time
    from .queue import (
        AWAITING_MANUAL_PUBLISH_NEXT_ATTEMPT,
        NEXT_ATTEMPT_NEEDS_OPERATOR,
        STATUS_NEEDS_OPERATOR,
        transition,
    )

    marks = ",".join("?" for _ in DELIVERY_KIND)
    rows = conn.execute(
        "SELECT id, project_name, short_index, platform, scheduled_at FROM deliveries "  # noqa: S608
        f"WHERE status='queued' AND shadow=0 AND platform IN ({marks}) ORDER BY id",
        tuple(DELIVERY_KIND),
    ).fetchall()
    items: Dict[Tuple[str, int], Dict[str, Any]] = {}
    for row in rows:
        try:
            found = record_violations(
                row["platform"], record_loader(row["project_name"], row["short_index"])
            )
        except Exception as exc:  # noqa: BLE001 -- an unreadable record is the drain's to report
            logger.info("platform limits: delivery %s not checked: %s", row["id"], exc)
            continue
        if not found:
            continue
        item = items.setdefault(
            (row["project_name"], row["short_index"]),
            {"ids": [], "platforms": [], "lines": [], "slot": row["scheduled_at"]},
        )
        item["ids"].append(row["id"])
        item["platforms"].append(row["platform"])
        item["lines"].extend(found)
    reasons: List[str] = []
    for (project, short_index), item in items.items():
        detail = "; ".join(item["lines"])
        held = [
            delivery_id
            for delivery_id in item["ids"]
            if transition(
                conn,
                delivery_id,
                "queued",
                STATUS_NEEDS_OPERATOR,
                next_attempt_at=AWAITING_MANUAL_PUBLISH_NEXT_ATTEMPT,
                next_attempt_reason=NEXT_ATTEMPT_NEEDS_OPERATOR,
                error_class="PlatformLimit",
                error_detail=detail[:500],
                lease_owner=None,
                lease_expires_at=None,
            )  # fmt: skip
        ]
        if not held:
            continue
        reason = (
            f"{project} short {short_index} is held, not posted to "
            f"{', '.join(sorted(set(item['platforms'])))}: {detail}. Drop that platform "
            "or cut a file that fits."
        )
        queue_time.record_alert(
            conn, queue_time.PLATFORM_LIMIT, project, reason,
            cause="content", now=now, short_index=short_index,
            slot_at=day_reel_gate.slot_iso(item["slot"]) or str(item["slot"] or ""),
        )  # fmt: skip
        reasons.append(reason)
    return reasons
