"""The proof receipt written after every scheduled item posts, by the pipeline itself:
the facts it is built from.

An item is one scheduled post: a day reel, a Short or a photo post, i.e. one
``(project_name, short_index)`` with a delivery row per platform. Once every row of
the item has finished and its follow-ups have had their turn, the scheduled drain
writes ONE receipt for it (``post_receipt_store.run_due_receipts``). No Claude
session or person writes it.

Every field is read back from the platform's own API, never copied from what was
sent (``post_receipt_check``). This module holds what the queue says: which row
counts per platform, the post id to read, what was approved (the signed photo-post
request, else the publish record; for YouTube the reviewed description the adapter
sends) and the journal day the item links. It reads local files and the queue only.

The receipt never changes a delivery row, never posts, deletes or retries a post,
and a failure inside it never fails the drain that runs it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from gomoveshift.publishing.meta_surfaces import STORY_POST_WINDOW

logger = logging.getLogger(__name__)

SCHEMA_ID = "gms.post_receipt/v1"
#: ``kind`` of every alert this module raises (the ``queue alerts --json`` shape).
ALERT_KIND = "receipt_red"
RECEIPTS_DIRNAME = "post_receipts"
#: The label every visual proof carries: it is drawn here, not captured from a platform.
VISUAL_LABEL = "overlay check, not a platform screenshot"

PLATFORMS = ("facebook", "instagram", "youtube")
META = ("facebook", "instagram")
DAY_REEL_PREFIX = "day-reel-"
KIND_DAY_REEL, KIND_SHORT, KIND_PHOTO_POST = "day_reel", "short", "photo_post"
SOURCE_QUEUE, SOURCE_PHOTO_SPOOL = "queue", "photo_post_spool"

#: A read-back that fails is tried once more this many seconds later.
RETRY_DELAY_S = 30.0
#: Not read before this long after the last platform went live: Graph and YouTube
#: can lag a just-published post's link and caption by a minute or two.
MIN_SETTLE = timedelta(minutes=10)
#: Written by then whatever is still outstanding (a row still retrying, a comment
#: never posted): what is missing is then red, never waited on for ever.
MAX_WAIT = timedelta(hours=6)
#: Only items whose newest post reached the queue within this long are swept: an
#: item from before receipts existed, or from before a longer outage, is left to
#: ``queue receipt-check`` instead of flooding one pass with old read-backs.
LOOKBACK = timedelta(days=3)
#: At most this many receipts per pass (oldest first); the rest wait for the next.
MAX_PER_PASS = 12
#: A story with no final mark is read back as it is this long after its feed post.
STORY_SETTLE = timedelta(hours=1)
#: Meta keeps a story readable for 24 h; after that its absence proves nothing.
STORY_READABLE_FOR = STORY_POST_WINDOW
#: Late (or early) beyond this many minutes from the slot is red. The same
#: setting and default the console's missed-slot alert uses.
LATE_ENV = "GMS_SLOT_MISSED_MIN"
DEFAULT_LATE_MIN = 30.0
#: A first comment given up after this many refusals (``meta_comments`` /
#: ``youtube_comments`` stop selecting the row) counts as finished, and red.
FIRST_COMMENT_GIVE_UP = 8

#: Statuses that end a row: nothing more will happen to it on its own.
_FINISHED = ("published", "failed_permanent", "cancelled", "missing_remote")
#: A story mark that ends the story's own pass (``meta_surfaces``).
_STORY_DONE = (
    "live",
    "already_live",
    "unconfirmed",
    "refused",
    "missed",
    "auto_verified",
    "auto_wrong",
    "auto_unverified",
)
_JOURNAL_URL = re.compile(r"\bhttps:/{2}[^\s<>\"/]{1,200}/journeys/[a-z0-9-]{1,60}/#day-[0-9]{1,3}")


class ReadBackError(RuntimeError):
    """A platform read-back that did not answer usably; the message says why."""


@dataclass(frozen=True)
class LivePost:
    """What a platform's API says about a post now."""

    link: Optional[str]
    live: bool
    posted_at: Optional[datetime]
    posted_at_field: str
    caption: Optional[str]
    title: Optional[str] = None
    #: A file the platform serves for the post (IG ``media_url``, FB ``source``).
    media_url: Optional[str] = None
    detail: str = ""


@dataclass(frozen=True)
class Frame:
    """One platform's frame for the visual proof, or why there is none."""

    ok: bool
    source: str
    image: Any = None  # a BGR numpy array when ok
    error: str = ""


# --- small helpers ------------------------------------------------------------------


def _utc(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if value is None or value == "":
        return None
    text = str(value).strip()
    if text.isdigit():
        return datetime.fromtimestamp(int(text), timezone.utc)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            moment = datetime.strptime(text, "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _iso(moment: Optional[datetime]) -> Optional[str]:
    return moment.astimezone(timezone.utc).isoformat() if moment else None


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split())


def late_after() -> timedelta:
    try:
        minutes = float(os.environ.get(LATE_ENV, DEFAULT_LATE_MIN))
    except ValueError:
        minutes = DEFAULT_LATE_MIN
    return timedelta(minutes=minutes)


def item_key(project: str, short_index: int) -> str:
    return f"{project}#{short_index}"


def _safe_name(source: str, project: str, short_index: int) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{project}_{short_index}")[:120]
    digest = hashlib.sha256(f"{source}\0{project}\0{short_index}".encode()).hexdigest()[:8]
    prefix = "photo-post_" if source == SOURCE_PHOTO_SPOOL else ""
    return f"{prefix}{base}_{digest}"


def kind_of(project: str, source: str, rows: Sequence[Mapping[str, Any]]) -> str:
    if project.startswith(DAY_REEL_PREFIX):
        return KIND_DAY_REEL
    if source == SOURCE_PHOTO_SPOOL or any(post_kind(r) == "photo" for r in rows):
        return KIND_PHOTO_POST
    return KIND_SHORT


#: ``upload_kind`` of the rows the photo deliveries post (Page photo, photo set,
#: Instagram photo and carousel).
PHOTO_UPLOAD_KINDS = frozenset(
    {"facebook_page_photo", "facebook_page_photo_set", "instagram_photo", "instagram_carousel"}
)


def post_kind(row: Mapping[str, Any]) -> str:
    """``"photo"`` for a photo or carousel post (a photo delivery's upload kind, or a
    publish record of format photo/carousel), else ``"video"``."""
    if str(row.get("upload_kind") or "") in PHOTO_UPLOAD_KINDS:
        return "photo"
    try:
        fmt = str(getattr(_record_of(row), "format", "") or "")
    except Exception:  # noqa: BLE001 -- no record: the row is a video unless it says otherwise
        return "video"
    return "photo" if fmt in ("photo", "carousel") else "video"


def _rows(conn, project: str, short_index: int) -> List[Dict[str, Any]]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM deliveries WHERE project_name=? AND short_index=? AND shadow=0 "
            "ORDER BY platform, id",
            (project, short_index),
        )
    ]


def _latest_per_platform(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The row that counts per platform: a published one, else the newest."""
    chosen: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        platform = row["platform"]
        if platform not in PLATFORMS:
            continue
        held = chosen.get(platform)
        if held is None or held["status"] != "published":
            chosen[platform] = dict(row)
    return chosen


def _table_exists(conn, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def _effective_live(row: Mapping[str, Any]) -> Optional[datetime]:
    """When the row went (or goes) live as the queue knows it: the platform's
    scheduled time when it was handed over for later, else the publish moment."""
    return _utc(row.get("platform_published_at")) or _utc(row.get("published_at"))


# --- what was approved --------------------------------------------------------------


def _photo_request(conn, row: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """The signed photo-post request snapshot (the approved caption), when the row
    was posted by a photo delivery."""
    for table in (
        "facebook_photo_attempts",
        "facebook_photo_set_attempts",
        "instagram_photo_attempts",
    ):
        if not _table_exists(conn, table):
            continue
        found = conn.execute(
            f"SELECT * FROM {table} WHERE delivery_id=?",  # noqa: S608 -- fixed names above
            (row["id"],),
        ).fetchone()
        if found is not None:
            out = dict(found)
            try:
                out["request"] = json.loads(out.get("request_json") or "{}")
            except ValueError:
                out["request"] = {}
            out["table"] = table
            return out
    return None


def _record_of(row: Mapping[str, Any]):
    from .plan_io import load_publish_plan

    path = row.get("sidecar_path")
    if not path:
        raise ValueError(f"{row['platform']}#{row['id']} has no publish record (no sidecar)")
    for record in load_publish_plan(path).shorts:
        if record.short_index == row["short_index"]:
            return record
    raise ValueError(f"{path} has no short {row['short_index']}")


def _youtube_description_sent(record) -> Tuple[str, str]:
    """The description the YouTube adapter sends: the Waypost-reviewed text composed
    from the Short's final-text review when the Short has clip places (as
    ``youtube_adapter.publish`` does), else the publish record's own description."""
    payload = record.payloads.youtube
    if not record.sampled_regions:
        return payload.description, "publish record"
    try:
        from seo_manager.analytics.final_text_surfaces import compose_description

        from .youtube_adapter import build_short_final_text_review

        review = build_short_final_text_review(record)
        return compose_description(review["surfaces"]), "final-text review (as sent)"
    except Exception as exc:  # noqa: BLE001 -- local rebuild only; no platform call
        return payload.description, (
            f"publish record (the reviewed description could not be rebuilt: "
            f"{type(exc).__name__}: {exc})"
        )


def approved_text(conn, row: Mapping[str, Any]) -> Tuple[Optional[Dict[str, str]], str]:
    """``({"caption": ..., "title": ...}, source)`` as approved, or ``(None, why)``.

    The signed photo-post request first (the words the owner approved on the day
    page), else the row's own publish record."""
    attempt = _photo_request(conn, row)
    if attempt and isinstance(attempt.get("request"), dict) and attempt["request"].get("caption"):
        return {
            "caption": str(attempt["request"]["caption"])
        }, f"signed request ({attempt['table']})"
    try:
        record = _record_of(row)
    except Exception as exc:  # noqa: BLE001 -- unreadable: no approved text to match
        return None, f"approved caption unknown: {exc}"
    payloads = record.payloads
    platform = row["platform"]
    if platform == "instagram" and payloads.instagram:
        return {"caption": payloads.instagram.caption}, "publish record"
    if platform == "facebook" and payloads.facebook:
        return {"caption": payloads.facebook.description}, "publish record"
    if platform == "youtube" and payloads.youtube:
        description, source = _youtube_description_sent(record)
        return {"caption": description, "title": payloads.youtube.title}, source
    return None, f"approved caption unknown: the publish record has no {platform} payload"


def day_link_of(conn, rows: Mapping[str, Mapping[str, Any]]) -> Optional[str]:
    """The journal day the item links, from its first comments or approved words."""
    texts = [str(r.get("first_comment_text") or "") for r in rows.values()]
    for row in rows.values():
        approved, _ = approved_text(conn, row)
        texts += list((approved or {}).values())
    for text in texts:
        found = _JOURNAL_URL.search(text or "")
        if found:
            return found[0]
    return None


def object_id(conn, row: Mapping[str, Any]) -> Optional[str]:
    """The id the platform knows the post by: YouTube's video id (``platform_upload_id``;
    ``platform_post_id`` is a playlist there), an Instagram photo post's media id (its
    ``platform_post_id`` is the permalink), else ``platform_post_id``."""
    if row["platform"] == "youtube":
        return row.get("platform_upload_id") or None
    if row["platform"] == "instagram" and _table_exists(conn, "instagram_photo_attempts"):
        found = conn.execute(
            "SELECT media_id FROM instagram_photo_attempts WHERE delivery_id=?", (row["id"],)
        ).fetchone()
        if found and found[0]:
            return str(found[0])
    return row.get("platform_post_id") or None
