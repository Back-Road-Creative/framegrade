"""Day reels from Drive: an owner's phone reel into the queue.

Blur is disabled by owner 2026-12-05: the render does not detect, mask or blur, and
no reel is held for an unverified privacy class. A reel is queued only when its output
has no location tags. Nor is a reel queued before its journal day is live: the
website day goes up first and the post links to it, so a reel with no link is held.
Nor before its day's photo post went live: the reel is booked about three hours after
it, at a brand calendar slot (``day_reel_schedule``), never "now". See
``docs/social-publishing-queue.md`` ("Day reels from Drive").
"""

from __future__ import annotations

import base64
import functools
import hashlib
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Union,
)

from .. import drive_names, reel_safe_zone
from ..instagram_hashtags import trim_instagram_caption
from ..journal_day.day_date import day_date_label
from ..pipeline.ffmpeg_filters import FONT_PATH, WEBSITE_TEXT, escape_ffmpeg_text
from ..pipeline.orchestrator_lock import GpuLockBusyError, acquire_gpu_lock, release_gpu_lock
from ..site_http import SITE_USER_AGENT, open_site  # noqa: F401 -- SITE_USER_AGENT re-exported
from . import (
    day_reel_gate,
    day_reel_schedule,
    platform_limits,
    queue_time,
    quote_places,
    reel_quote,
    reel_sights,
    refusals,
)
from .asset_plan import build_asset_sidecar, write_asset_bundle
from .enqueue_from_plan import (
    DeliveryPlanConflictError,
    PublishPlanSidecarError,
    enqueue_from_plan_sidecar,
)
from .media_fingerprint import fingerprint_media, verify_media
from .plan_io import load_publish_plan
from .queue import open_queue_db, pause_for_auth
from .story_variant import story_length_problems

logger = logging.getLogger(__name__)

REQUEST_SCHEMA = "gms.day_reel_request/v1"
#: A day reel goes to all three (owner, R10/R16) unless its request names a subset
#: (owner, 2026-12-07: the Day 21 reel went to YouTube Shorts only, "1 short only").
PLATFORMS = ("facebook", "instagram", "youtube")
#: A reel YouTube would not treat as a Short (landscape, or longer than
#: ``MAX_SHORT_SECONDS``) is refused, never queued without YouTube unasked
#: (owner, 2026-11-30).
YOUTUBE = "youtube"
#: YouTube Shorts: vertical or square, up to three minutes (``platform_limits``' table).
MAX_SHORT_SECONDS = float(platform_limits.LIMITS[("youtube", "short")].max_seconds)
#: ``videos.insert`` limits: title 100 characters, tags 500 in total.
MAX_YOUTUBE_TITLE_CHARS = 100
MAX_YOUTUBE_TAG_CHARS = 450
#: The YouTube upload guard (``drive.youtube_upload_filename_pattern``) admits
#: only canonical names, so the one render every platform shares is a short.
RENDER_NAME = "short_01.mp4"
#: Instagram's caption limit; Facebook's is far larger.
MAX_CAPTION_CHARS = 2200
#: Every day reel's Instagram caption carries this line (owner, R15): Instagram
#: links in captions are not clickable, so the journal day is reached from the bio.
#: Instagram only: Facebook carries the journal link as its first comment and
#: YouTube in its description; neither has a bio link (:func:`without_bio`).
BIO_LINE = "Full story at the link in our bio."
REMOTE = "gmsdayreels"
_FIELDS = {
    "schema",
    "video_file_id",
    "caption",
    "recording_date",
    # The platforms the reel goes to, a non-empty list of distinct names from
    # ``PLATFORMS``; absent means all three (R10).
    "platforms",
    "at",
    "journal_url",
    "title_card",
    "place",
    "country",
    "quote",
    # Where the quote comes from (``reel_quote``): required with a quote, refused without.
    "quote_source",
    "sights",
    "shots",
    "quote_shot",
    "photo_post_at",
    # A photo reel: the sha256 of its reel-plan.json (journal-day, before the Approve).
    "reel_plan_sha256",
    # A local reel video: the digest of the render inputs the owner saw in the journal-day
    # preview (:func:`reel_render_inputs_sha256`); the render refuses when they differ.
    "preview_inputs_sha256",
    "approved_in_chat",
}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_JOURNAL_URL = re.compile(r"https://(?:www\.)?gomoveshift\.com/[^\s<>\"]{0,300}")
_HASHTAG = re.compile(r"#(\w+)")
_DRIVE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{9,127}")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_PASTE_START = "Paste the following into your remote machine --->"
_PASTE_END = "<---End paste"
#: Listing and reading a request are tiny calls: give up inside a minute instead of letting
#: rclone's pacer back off for the cron's whole budget when Google throttles or a TLS
#: handshake stalls. The next hourly run retries.
READ_TIMEOUT_S = 60.0
READ_FLAGS = ("--low-level-retries", "2", "--contimeout", "15s")
_THROTTLED = re.compile(r"rateLimitExceeded|RATE_LIMIT_EXCEEDED|Quota exceeded|Rate limited", re.I)
#: A reel held this long for its journal link raises one health incident: the trip is
#: probably missing from the site's ``/journal-trips.json``, not just not built yet.
LINK_HOLD_INCIDENT_AFTER = timedelta(hours=24)
LINK_HOLD_KIND = "day_reel_held_for_link"
#: A reel held this long for its day's photo post to go live raises one incident too.
PHOTO_HOLD_KIND = "day_reel_held_for_photo_post"
#: Two or more request files answer to one name (same name, a case variant or a Drive
#: ``"name (1).json"`` copy): none of them is read or rendered, one incident says which.
AMBIGUOUS_NAME_KIND = "day_reel_ambiguous_name"
#: A photo reel whose plan is missing, changed or does not match its stills: refused,
#: never re-planned, with one health incident so it does not go quiet.
PLAN_REFUSED_KIND = "day_reel_plan_refused"
#: A photo reel's folder in the local inbox: ``<reel id>.photo-reel/`` holding
#: ``reel-plan.json`` and the developed stills it names.
PHOTO_REEL_SUFFIX = ".photo-reel"


class DriveReadError(RuntimeError):
    """rclone could not list, read or download from the request folder."""


@dataclass(frozen=True)
class DayReelRequest:
    name: str
    video_file_id: str
    caption: str
    recording_date: str
    #: The earliest the reel may post; it still waits for its slot (``day_reel_schedule``).
    at: Optional[str]
    journal_url: Optional[str] = None
    #: The opening title card's words; None for the default (the day's date). The card
    #: is never off, and its words always name the day (R26).
    title_card: Optional[str] = None
    #: The place the request names. What is burned is checked against the
    #: clip's GPS first (:func:`checked_place`); with none named, the county.
    place: str = ""
    #: The journey's country: picks the title card's flag (none for a country
    #: with no flag here, or no country at all: never another country's, R4).
    country: Optional[str] = None
    #: A short line of words faded in after the title card; "" for none.
    quote: str = ""
    #: The day's sights ("Assaranca Waterfall and Granny's Pass"): the opening card's
    #: words over the flag in place of ``Day N``, and the head of the reel's title and
    #: descriptions (owner, 2026-12-06); "" for none.
    sights: str = ""
    #: The reel's shots in order (a mixed reel of clips and photos), each with what it
    #: shows: the card must name the shot under it and the quote goes over one of them.
    shots: Tuple["reel_sights.Shot", ...] = ()
    #: The label of the shot the quote is shown over (approved with the quote): it is
    #: centred there, never across a cut. Required when a reel with shots has a quote.
    quote_shot: str = ""
    #: When the owner says the day's photo post went live (UTC ISO), for a photo post
    #: published outside the media bridge (from a browser). Used only while the spool
    #: has no published row for the day (:func:`_reel_slot`). A value that is not a
    #: time with a UTC offset is kept as given and holds the reel, saying why.
    photo_post_at: Optional[str] = None
    #: A photo reel: the sha256 of the reel-plan.json it must be rendered from
    #: (:func:`drop_local_photo_reel`); "" for a reel video.
    reel_plan_sha256: str = ""
    #: A local reel video: the digest of the render inputs previewed and approved
    #: (:func:`reel_render_inputs_sha256`); "" for a request with no preview.
    preview_inputs_sha256: str = ""
    #: The quote's source record (``reel_quote.problems`` passed): its kind, tier, rights,
    #: attribution, cited page and verification. None with no quote.
    quote_source: Optional[dict] = field(default=None, hash=False)
    #: The owner's approval of this reel given in a chat
    #: (``day_reel_gate.CHAT_EVIDENCE``), recorded verbatim with the queued rows and
    #: bound to the render queued; None when the approval is still to come.
    approved_in_chat: Optional[str] = None
    #: Where the reel goes, in ``PLATFORMS`` order: all three unless the request names
    #: a subset (owner, 2026-12-07).
    platforms: Tuple[str, ...] = PLATFORMS

    @property
    def quote_shown(self) -> str:
        """What the reel burns: the quote's words, then its attribution."""
        return reel_quote.shown_text(self.quote, self.quote_source)


@dataclass(frozen=True)
class Outcome:
    """``state``: enqueued | held (retried next run) | refused (recorded,
    never retried) | done (handled by an earlier run) | would-process |
    would-refuse (dry run)."""

    name: str
    state: str
    reason: str = ""
    delivery_ids: Tuple[int, ...] = ()


def parse_request(name: str, text: str) -> DayReelRequest:
    """Validate one request file. Raises ``ValueError`` naming the bad field."""
    try:
        doc = json.loads(text)
    except (TypeError, ValueError):
        raise ValueError(f"{name}: not valid JSON") from None
    if not isinstance(doc, dict):
        raise ValueError(f"{name}: not a JSON object")
    if doc.get("schema") != REQUEST_SCHEMA:
        raise ValueError(f"{name}: schema must be {REQUEST_SCHEMA!r}")
    unknown = sorted(set(doc) - _FIELDS)
    if unknown:
        raise ValueError(f"{name}: unknown field(s) {unknown}")

    video_file_id = doc.get("video_file_id")
    if not isinstance(video_file_id, str) or not _DRIVE_ID.fullmatch(video_file_id):
        raise ValueError(f"{name}: video_file_id is not a Drive file id")

    caption = doc.get("caption")
    if not isinstance(caption, str) or not caption.strip():
        raise ValueError(f"{name}: caption is required")
    if len(caption) > MAX_CAPTION_CHARS:
        raise ValueError(f"{name}: caption is over {MAX_CAPTION_CHARS} characters")
    try:
        reel_caption(caption)  # the Instagram caption, bio line included, must fit
    except ValueError as exc:
        raise ValueError(f"{name}: {exc}") from None

    recording_date = doc.get("recording_date")
    try:
        if not isinstance(recording_date, str) or not _DATE.fullmatch(recording_date):
            raise ValueError
        date.fromisoformat(recording_date)
    except ValueError:
        raise ValueError(f"{name}: recording_date must be YYYY-MM-DD") from None

    at = doc.get("at")
    if at is not None:
        try:
            parsed = datetime.fromisoformat(at) if isinstance(at, str) else None
        except ValueError:
            parsed = None
        if parsed is None or parsed.tzinfo is None:
            raise ValueError(f"{name}: at must be an ISO-8601 time with a UTC offset")
        at = parsed.astimezone(timezone.utc).isoformat()

    journal_url = doc.get("journal_url")
    if journal_url is not None and (
        not isinstance(journal_url, str) or not _JOURNAL_URL.fullmatch(journal_url)
    ):
        raise ValueError(f"{name}: journal_url must be an https://gomoveshift.com/ page")
    if journal_url is not None and not _DAY_ANCHOR.search(journal_url):
        raise ValueError(f"{name}: journal_url must name its day (end in #day-N)")

    place = doc.get("place")
    if place is not None and (
        not isinstance(place, str)
        or not place.strip()
        or len(place) > MAX_TITLE_CARD_CHARS
        or "\n" in place
    ):
        raise ValueError(
            f"{name}: place must be one line of at most {MAX_TITLE_CARD_CHARS} characters"
        )
    if place is not None:
        try:
            place_lines(place)
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from None
    country = doc.get("country")
    if country is not None and (
        not isinstance(country, str) or not country.strip() or len(country) > 60 or "\n" in country
    ):
        raise ValueError(f"{name}: country must be one line of at most 60 characters")
    quote = doc.get("quote")
    if quote is not None and (
        not isinstance(quote, str)
        or not quote.strip()
        or len(quote) > MAX_QUOTE_CHARS
        or "\n" in quote
    ):
        raise ValueError(f"{name}: quote must be one line of at most {MAX_QUOTE_CHARS} characters")
    if isinstance(quote, str):
        try:
            quote_lines(quote)
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from None
    quote_source = doc.get("quote_source")
    if quote is None and quote_source is not None:
        raise ValueError(f"{name}: quote_source without a quote")
    if quote is not None:
        # The Irish quote's gate: source kind, tier, rights, attribution, the cap on a
        # copyrighted line, verified word for word, fits the clip (reel_quote).
        found = reel_quote.problems(quote, quote_source)
        if found:
            raise ValueError(f"{name}: quote_source: " + "; ".join(found))
        try:
            quote_lines(reel_quote.shown_text(quote, quote_source))
        except ValueError as exc:
            raise ValueError(f"{name}: with its attribution, {exc}") from None
    sights = doc.get("sights")
    if sights is not None and (
        not isinstance(sights, str)
        or not sights.strip()
        or len(sights) > MAX_SIGHTS_CHARS
        or "\n" in sights
    ):
        raise ValueError(
            f"{name}: sights must be one line of at most {MAX_SIGHTS_CHARS} characters"
        )
    if isinstance(sights, str):
        problems = reel_sights.time_word_problems(sights)
        if problems:
            raise ValueError(f"{name}: " + "; ".join(problems))
        try:
            sights_card_lines(sights)
        except ValueError as exc:
            raise ValueError(f"{name}: sights {exc}") from None
    shots = doc.get("shots")
    if shots is not None:
        shots = reel_sights.parse_shots(shots, name=f"{name}: shots")
    quote_shot = doc.get("quote_shot")
    if quote_shot is not None and (not isinstance(quote_shot, str) or not quote_shot.strip()):
        raise ValueError(f"{name}: quote_shot must name one of the reel's shots")
    if quote_shot is not None and (not shots or not quote):
        raise ValueError(f"{name}: quote_shot needs both a quote and the reel's shots")
    if shots and quote and quote_shot is None:
        raise ValueError(
            f"{name}: a reel with shots names the shot its quote goes over (quote_shot), "
            "so the quote never lands on footage it was not chosen for"
        )
    if quote_shot is not None:
        try:
            reel_sights.quote_start_for(
                quote_shot, shots, card_seconds=TITLE_CARD_SECONDS,
                gap=QUOTE_GAP_SECONDS, seconds=QUOTE_SECONDS,
            )  # fmt: skip
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from None
    title_card = doc.get("title_card")
    if title_card is not None and (
        not isinstance(title_card, str)
        or not title_card.strip()
        or len(title_card) > MAX_TITLE_CARD_CHARS
        or "\n" in title_card
    ):
        raise ValueError(
            f"{name}: title_card must be one line of at most {MAX_TITLE_CARD_CHARS} "
            "characters naming the day; every day reel opens with its Day N card"
        )
    if title_card is not None:
        try:
            title_font_size(title_card.strip())
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from None

    photo_post_at = doc.get("photo_post_at")
    if photo_post_at is not None:
        try:
            photo_post_at = day_reel_schedule.owner_stated_time(photo_post_at).isoformat()
        except ValueError:
            # Held (not refused) by the slot step, so the owner can fix the file.
            if not isinstance(photo_post_at, str):
                photo_post_at = f"{photo_post_at!r} (not a string)"

    reel_plan_sha256 = doc.get("reel_plan_sha256")
    if reel_plan_sha256 is not None and (
        not isinstance(reel_plan_sha256, str) or not _SHA256.fullmatch(reel_plan_sha256)
    ):
        raise ValueError(f"{name}: reel_plan_sha256 must be 64 lower-case hex digits")
    preview_inputs_sha256 = doc.get("preview_inputs_sha256")
    if preview_inputs_sha256 is not None and (
        not isinstance(preview_inputs_sha256, str) or not _SHA256.fullmatch(preview_inputs_sha256)
    ):
        raise ValueError(f"{name}: preview_inputs_sha256 must be 64 lower-case hex digits")
    platforms = _requested_platforms(name, doc["platforms"]) if "platforms" in doc else PLATFORMS
    approved_in_chat = doc.get("approved_in_chat")
    if approved_in_chat is not None:
        try:
            day_reel_gate.chat_evidence(approved_in_chat)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name}: approved_in_chat {exc}") from None
    # The caption's first line opens the reel on Facebook and Instagram: never only a
    # place (owner, 2026-12-06). Judged as it is sent, led by the day's sights when the
    # request names them (``lead_with_sights``); refused at the hand-over, before the
    # Approve and the render.
    from ..reel_title import caption_lead_problem

    sent = lead_with_sights(caption, sights if isinstance(sights, str) else "")
    lead = caption_lead_problem(
        sent, [p for p in (place, country) if isinstance(p, str)], where="caption's first line"
    )
    if lead:
        raise ValueError(f"{name}: {lead}")

    return DayReelRequest(
        name=name,
        video_file_id=video_file_id,
        caption=caption,
        recording_date=recording_date,
        at=at,
        journal_url=journal_url,
        title_card=title_card.strip() if title_card else None,
        place=place.strip() if place else "",
        country=country.strip() if country else None,
        quote=" ".join(quote.split()) if quote else "",
        sights=" ".join(sights.split()) if sights else "",
        shots=shots or (),
        quote_shot=" ".join(quote_shot.split()) if quote_shot else "",
        photo_post_at=photo_post_at,
        quote_source=quote_source if quote else None,
        reel_plan_sha256=reel_plan_sha256 or "",
        preview_inputs_sha256=preview_inputs_sha256 or "",
        approved_in_chat=approved_in_chat,
        platforms=platforms,
    )


def _requested_platforms(name: str, value) -> Tuple[str, ...]:
    """A request's ``platforms``: a non-empty list of distinct names from
    :data:`PLATFORMS`, returned in that order. Raises ``ValueError`` naming the
    bad value, so nothing is queued on a typo."""
    if not isinstance(value, list) or not value:
        raise ValueError(f"{name}: platforms must be a non-empty list of {list(PLATFORMS)}")
    for item in value:
        if not isinstance(item, str) or item not in PLATFORMS:
            raise ValueError(
                f"{name}: platforms has {item!r}; each must be one of {list(PLATFORMS)}"
            )
    if len(set(value)) != len(value):
        dup = next(p for p in value if value.count(p) > 1)
        raise ValueError(f"{name}: platforms names {dup!r} more than once")
    return tuple(p for p in PLATFORMS if p in value)


def without_bio(caption: str) -> str:
    """``caption`` without :data:`BIO_LINE`: the Facebook and YouTube text (R15).
    What stood before and after the line (the hashtags) is kept, a blank line apart."""
    text = caption.strip()
    at = text.find(BIO_LINE)
    if at < 0:
        return text
    before, after = text[:at].rstrip(), text[at + len(BIO_LINE) :].strip()
    return "\n\n".join(part for part in (before, after) if part)


_TRAILING_TAGS = re.compile(r"(?:(?:^|\s+)#\w+)+\s*$")


def _trailing_tags(body: str) -> Tuple[str, str, str]:
    """``(prose, separator, hashtags)``: ``body`` split before the hashtags it ends with
    (``separator`` is a blank line when they stood on their own line, else a space)."""
    match = _TRAILING_TAGS.search(body)
    if not match:
        return body, "", ""
    tags = match.group().strip()
    sep = "\n\n" if "\n" in match.group()[: match.group().index("#")] else " "
    return body[: match.start()].rstrip(), sep, tags


def reel_caption(caption: str) -> str:
    """The Instagram caption: ``caption`` carrying :data:`BIO_LINE` (appended
    when missing) within :data:`MAX_CAPTION_CHARS`. Over the limit, only the prose
    is cut (at a word, with an ellipsis); the hashtags it ends with, the bio line
    and anything after it are kept whole. Raises ``ValueError`` when even those
    do not fit. Facebook and YouTube get :func:`without_bio`.

    Its hashtags are first cut to Instagram's cap (``INSTAGRAM_MAX_HASHTAGS``),
    the first written kept; Facebook's text keeps them all."""
    text = trim_instagram_caption(caption.strip())
    at = text.find(BIO_LINE)
    if at < 0:
        body, tail = text, BIO_LINE
    else:
        body, tail = text[:at].rstrip(), text[at:]
    joined = f"{body}\n\n{tail}" if body else tail
    if len(joined) <= MAX_CAPTION_CHARS:
        return joined
    prose, sep, tags = _trailing_tags(body)
    kept = f"{sep}{tags}\n\n{tail}" if tags else f"\n\n{tail}"
    room = MAX_CAPTION_CHARS - len(kept) - 1  # the ellipsis
    if room < 1 or not prose:
        raise ValueError(f"the bio line and hashtags alone are over {MAX_CAPTION_CHARS} characters")
    cut = prose[:room]
    if len(prose) > room and " " in cut.strip():
        cut = cut.rsplit(" ", 1)[0]
    return f"{cut.rstrip(' ,;:-')}\u2026{kept}"


def youtube_title(caption: str, recording_date: str) -> str:
    """The Short's title: the caption's first line without hashtags, at most
    100 characters (cut at a word), no angle brackets (``videos.insert``
    refuses them). A caption that is only hashtags names the day."""
    first = caption.strip().splitlines()[0] if caption.strip() else ""
    text = " ".join(_HASHTAG.sub("", first).replace("<", "").replace(">", "").split())
    text = text.strip(" ,;:-")
    if not text:
        text = f"GoMoveShift day reel, {date.fromisoformat(recording_date):%d %b %Y}"
    if len(text) <= MAX_YOUTUBE_TITLE_CHARS:
        return text
    cut = text[: MAX_YOUTUBE_TITLE_CHARS - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return cut + "\u2026"


_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _bare_place(text: str, place: str) -> bool:
    """``text`` is only a place name: the reel's place line, a county or a region."""
    from ..journal_day.regions import IRISH_COUNTIES

    norm = " ".join(text.casefold().replace("county ", "").split()).strip(" ,.;:")
    bare = {" ".join(place.casefold().replace("county ", "").split()).strip(" ,.;:")}
    bare |= {c.casefold() for c in IRISH_COUNTIES}
    return not norm or norm in bare


def lead_with_sights(caption: str, sights: str) -> str:
    """``caption`` led by the day's sights on a line of their own (owner, 2026-12-06:
    the sights are "the title or description of all reels"); as it is without any, or
    when it already opens with them."""
    sights = " ".join((sights or "").split())
    if not sights or (caption or "").lstrip().casefold().startswith(sights.casefold()):
        return caption
    return f"{sights}\n\n{caption}" if caption else sights


def day_reel_title(
    day: str, place: str, caption: str, recording_date: str, sights: str = ""
) -> str:
    """The day reel's YouTube title (owner, 2026-12-06: a reel titled only "County
    Donegal" is "a horrible title"). It opens with ``day``, the day's date (``Sat 5 Dec
    2026``; owner, 2026-12-08: never "Day N"), then:

    - the day's ``sights``, then the place line when it fits and is not already said
      (``Sat 5 Dec 2026: Assaranca Waterfall and Granny's Pass, County Donegal``);
    - otherwise the caption's first line when it says more than a place, else its first
      sentence after its place line (``Fri 4 Dec 2026: The cows came down to see me off.``).

    A title that would be only a place name (the place line, a county) never goes out:
    it falls back to ``<date>, <place>, GoMoveShift``. Same limits as
    :func:`youtube_title` (100 characters, no angle brackets, no hashtags)."""
    headline = " ".join((sights or "").split())
    lines = [
        " ".join(_HASHTAG.sub("", ln).split())
        for ln in (caption or "").strip().splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    lines = [ln for ln in lines if ln]
    if headline and not _bare_place(headline, place):
        text = f"{day}: {headline}" if day else headline
        if place and place.casefold() not in text.casefold():
            joined = f"{text}, {place}"
            text = joined if len(joined) <= MAX_YOUTUBE_TITLE_CHARS else text
    elif lines and not _bare_place(lines[0], place) and len(lines) > 1:
        text = f"{day}: {lines[0]}" if day else lines[0]
    elif lines:
        prose = " ".join(lines[1:] if len(lines) > 1 else lines)
        first = _SENTENCE.split(prose)[0]
        text = f"{day}: {first}" if day else first
    else:
        text = ""
    if not text or _bare_place(text.split(":", 1)[-1], place):
        text = ", ".join(x for x in (day, place, "GoMoveShift") if x)
    return youtube_title(text, recording_date)


def youtube_tags(caption: str) -> Tuple[str, ...]:
    """The caption's hashtags, in order, deduplicated, within the tag limit."""
    tags, total = [], 0
    for tag in dict.fromkeys(_HASHTAG.findall(caption)):
        if total + len(tag) + 1 > MAX_YOUTUBE_TAG_CHARS:
            break
        tags.append(tag)
        total += len(tag) + 1
    return tuple(tags)


def youtube_description(caption: str, journal_url: str) -> str:
    """The caption verbatim, the journal day it links to, and ``#Shorts``.
    Angle brackets go: ``videos.insert`` refuses them. Raises ``ValueError``
    without a link: every day reel leads to its journal day."""
    if not journal_url or not journal_url.strip():
        raise ValueError("a day reel's description needs its journal day link")
    return _short_description(caption, f"Read the full day: {journal_url.strip()}")


def youtube_short_description(caption: str) -> str:
    """:func:`youtube_description` for a Short with no journal day (a media
    bridge Picker reel, ``youtube_short_delivery``): the caption verbatim and
    ``#Shorts``, the same rules, without the journal line."""
    return _short_description(caption, None)


def _short_description(caption: str, link_line: Optional[str]) -> str:
    parts = [caption.strip().replace("<", "").replace(">", "")]
    if link_line:
        parts.append(link_line)
    if "#shorts" not in caption.lower():
        parts.append("#Shorts")
    return "\n\n".join(parts)


JOURNAL_SITE = "https://gomoveshift.com"
JOURNAL_TRIPS_URL = JOURNAL_SITE + "/journal-trips.json"
# The site answers HTTP 403 to urllib's default "Python-urllib/3.x" agent (2026-12-04:
# every day reel held as "no journal day link"), so its reads go through ``site_http``,
# which names the agent (SITE_USER_AGENT) on every request to the site.
_SITE_HEADERS = {"Accept": "application/json"}
MAX_JOURNAL_TRIPS_BYTES = 256 * 1024
_TRIP_SLUG = re.compile(r"[a-z0-9-]{1,60}")


class JournalLinkMissingError(LookupError):
    """No journal day link this run; the message says why, so a site problem
    (fetch failed, malformed list) reads apart from a missing or doubled trip."""


def journal_day_link(trips_text: str, recording_date: str) -> Optional[str]:
    """The live journal page for the trip day a reel was filmed on, or None.

    ``trips_text`` is the site's ``/journal-trips.json``: ``{"trips": [{slug,
    start, days, ...}]}``. Day *n* of a trip is ``start + n - 1``, the numbering
    the journal page itself uses for its ``#day-n`` sections. A date that falls
    in no trip's window, a malformed list, or two trips claiming the same date
    give None, and the reel is held until its day is live: a link to the wrong
    day is never guessed. ``_journal_day`` says which of those it was.
    """
    return _journal_day(trips_text, recording_date)[0]


def _journal_day(trips_text: str, recording_date: str) -> Tuple[Optional[str], str]:
    """``(link, "")``, or ``(None, why)``."""
    try:
        filmed = date.fromisoformat(recording_date)
        trips = json.loads(trips_text).get("trips")
    except (TypeError, ValueError, AttributeError):
        return None, "the site's trip list is malformed (not a JSON object)"
    if not isinstance(trips, list):
        return None, "the site's trip list is malformed (no trips list)"
    links = []
    for trip in trips:
        if not isinstance(trip, dict):
            continue
        slug, start, days = trip.get("slug"), trip.get("start"), trip.get("days")
        if not (isinstance(slug, str) and _TRIP_SLUG.fullmatch(slug)):
            continue
        if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 366:
            continue
        try:
            first = date.fromisoformat(start) if isinstance(start, str) else None
        except ValueError:
            continue
        if first is None:
            continue
        n = (filmed - first).days + 1
        if 1 <= n <= days:
            links.append(f"{JOURNAL_SITE}/journeys/{slug}/#day-{n}")
    if not links:
        return None, f"no trip in the site's trip list covers {recording_date}"
    if len(links) > 1:
        return None, f"{len(links)} trips in the site's trip list overlap on {recording_date}"
    return links[0], ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect is a refusal: never follow it off the site


def fetch_journal_trips(timeout_s: float = 20.0) -> Optional[str]:
    """GET the site's public trip list (first-party, no data sent), or None."""
    return _fetch_trips(timeout_s)[0]


def _fetch_trips(timeout_s: float = 20.0) -> Tuple[Optional[str], str]:
    """``(text, "")``, or ``(None, why the fetch failed)``."""
    try:
        with open_site(
            JOURNAL_TRIPS_URL, timeout=timeout_s, headers=_SITE_HEADERS, handlers=(_NoRedirect(),)
        ) as response:
            if response.status != 200:
                return None, f"HTTP {response.status}"
            data = response.read(MAX_JOURNAL_TRIPS_BYTES + 1)
    except Exception as exc:  # any network failure only means "no link this time": the reel waits
        return None, f"{type(exc).__name__}: {exc}"
    if len(data) > MAX_JOURNAL_TRIPS_BYTES:
        return None, f"over {MAX_JOURNAL_TRIPS_BYTES // 1024} KB"
    return data.decode("utf-8", errors="replace"), ""


#: One trip's public read can carry every day's text and photo keys; far below this.
MAX_JOURNAL_TRIP_BYTES = 4 * 1024 * 1024
_DAY_LINK = re.compile(
    r"https://(?:www\.)?gomoveshift\.com/journeys/([a-z0-9-]{1,60})/#day-([1-9][0-9]{0,2})"
)


class JournalDayUnknownError(LookupError):
    """Whether a journal day is public can't be told this run; the message says why."""


def journal_day_public(link: str, timeout_s: float = 20.0) -> bool:
    """True when the journal day ``link`` points at is public on the site, False while
    it is not (a draft waiting for the day's Approve, or not saved yet).

    It reads the trip as any visitor does: an unsigned ``GET /api/journal/<trip>``,
    which never shows a draft day (and on a site without drafts shows every day).
    A trip the site does not know (404) is not public. Anything else that can't be
    read, a redirect included, raises :class:`JournalDayUnknownError`: the reel waits
    rather than link to a page that may not be there."""
    match = _DAY_LINK.fullmatch((link or "").strip())
    if not match:
        raise JournalDayUnknownError(f"{link!r} names no /journeys/<trip>/#day-N page")
    slug, n = match.groups()
    url = f"{JOURNAL_SITE}/api/journal/{slug}"
    try:
        with open_site(
            url, timeout=timeout_s, headers=_SITE_HEADERS, handlers=(_NoRedirect(),)
        ) as response:
            if response.status != 200:
                raise JournalDayUnknownError(f"{url} answered HTTP {response.status}")
            data = response.read(MAX_JOURNAL_TRIP_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise JournalDayUnknownError(f"{url} answered HTTP {exc.code}") from None
    except JournalDayUnknownError:
        raise
    except Exception as exc:  # any network failure only means "can't tell": the reel waits
        raise JournalDayUnknownError(f"reading {url} failed ({type(exc).__name__}: {exc})")
    if len(data) > MAX_JOURNAL_TRIP_BYTES:
        raise JournalDayUnknownError(f"{url} is over {MAX_JOURNAL_TRIP_BYTES // 1024} KB")
    try:
        days = json.loads(data.decode("utf-8", errors="replace")).get("days")
    except (ValueError, AttributeError):
        raise JournalDayUnknownError(f"{url} did not answer a JSON trip") from None
    if not isinstance(days, dict):
        raise JournalDayUnknownError(f"{url} answered no days")
    return bool(days.get(n))


def lookup_journal_link(recording_date: str) -> str:
    """The journal day link, or ``JournalLinkMissingError`` saying why there is none."""
    trips, why = _fetch_trips()
    if trips is None:
        raise JournalLinkMissingError(f"fetching the site's trip list failed ({why})")
    link, why = _journal_day(trips, recording_date)
    if link is None:
        raise JournalLinkMissingError(why)
    return link


_JOURNEY_LINK = re.compile(re.escape(JOURNAL_SITE) + r"/journeys/([a-z0-9-]{1,60})/")


def trip_country(trips_text: str, journal_url: str, recording_date: str) -> Optional[str]:
    """The ``country`` of the reel's trip in the site's trip list, or None.

    The trip is the one the journal link names (``/journeys/<slug>/``), else
    the one trip whose posting window (``start`` through ``start + days - 1``)
    covers the recording date. None when the list is malformed, no single trip
    matches, or the trip has no usable country (one line, at most 60
    characters)."""
    try:
        trips = json.loads(trips_text).get("trips")
    except (TypeError, ValueError, AttributeError):
        return None
    if not isinstance(trips, list):
        return None
    trips = [t for t in trips if isinstance(t, dict)]
    named = _JOURNEY_LINK.match(journal_url or "")
    if named:
        match = [t for t in trips if t.get("slug") == named.group(1)]
    else:
        try:
            filmed = date.fromisoformat(recording_date)
        except (TypeError, ValueError):
            return None
        match = []
        for trip in trips:
            days = trip.get("days")
            try:
                first = date.fromisoformat(trip.get("start"))
            except (TypeError, ValueError):
                continue
            if not isinstance(days, int) or isinstance(days, bool) or days < 1:
                continue
            if 0 <= (filmed - first).days < days:
                match.append(trip)
    if len(match) != 1:
        return None
    country = match[0].get("country")
    if not isinstance(country, str):
        return None
    country = country.strip()
    if not country or len(country) > 60 or "\n" in country or "\r" in country:
        return None
    if re.fullmatch(r"[A-Za-z]{2}", country):  # an ISO code ("IE") reads as its name
        from gomoveshift.journal_day.regions import country_name

        country = country_name(country) or country
    return country


def lookup_trip_country(journal_url: str, recording_date: str) -> Optional[str]:
    """The reel's trip country from the site's trip list, or None (logged)
    when the list can't be read or names no country for the trip."""
    trips, why = _fetch_trips()
    if trips is None:
        logger.warning("day reel country: fetching the site's trip list failed (%s)", why)
        return None
    country = trip_country(trips, journal_url, recording_date)
    if country is None:
        logger.info("day reel country: the trip list gives no country for %s", journal_url)
    return country


#: Where a day reel's journal link is its first comment. Instagram links in comments are
#: not clickable, so its comment points at the bio link instead (no link, no hashtags).
JOURNAL_COMMENT_PLATFORMS = ("youtube", "facebook", "instagram")
BIO_POINTER = "link in our bio."


def journal_first_comment(platforms, journal_url: str, recording_date: str = "") -> dict:
    """The day reel's first comments: the journal day link, on each routed
    platform in :data:`JOURNAL_COMMENT_PLATFORMS`, led by the day's date
    (``Wed 25 Nov 2026 in full: <link>``; owner, 2026-12-08: dates, never "Day N").
    Instagram's is ``<date> in full: link in our bio.`` (:data:`BIO_POINTER`), never a link
    (not clickable there) and never a hashtag (its cap counts caption + comment).
    The queue's comment step posts them, so no comment is ever posted by hand."""
    link = journal_url.strip()
    label = reel_date_label(recording_date)
    text = f"{label} in full: {link}" if label and _DAY_ANCHOR.search(link) else link
    bio = f"{label} in full: {BIO_POINTER}" if label else f"Read the full day: {BIO_POINTER}"
    return {
        p: (bio if p == "instagram" else text) for p in platforms if p in JOURNAL_COMMENT_PLATFORMS
    }


def _short_platforms(request: DayReelRequest, media) -> Tuple[Tuple[str, ...], str]:
    """The platforms the request names, all three when it names none. Returns
    ``(platforms, refusal)``: a render YouTube would not take as a Short
    (landscape, or over ``MAX_SHORT_SECONDS``) is refused whole, never queued
    to fewer platforms than the request names (owner, 2026-11-30)."""
    problems = [short_problem(media)] if short_problem(media) else []
    # Every other chosen platform's own limits (Facebook 90 s, Instagram 300 MB, ...): the
    # reel is refused whole, never queued to fewer platforms than the request names.
    problems += platform_limits.media_violations(
        [p for p in request.platforms if p != YOUTUBE], media
    )
    if problems:
        return (), "not queued: " + "; ".join(problems)
    return request.platforms, ""


def short_problem(media) -> str:
    """Why YouTube would not take ``media`` (``width``, ``height``,
    ``duration_seconds``) as a Short, or ``""``: landscape, or over
    :data:`MAX_SHORT_SECONDS`. Day reels and the media bridge's Picker reels
    (``youtube_short_delivery``) share it."""
    if media.width > media.height:
        return "a landscape reel can't go to YouTube Shorts; render it vertical"
    if float(media.duration_seconds) > MAX_SHORT_SECONDS:
        return f"a reel over {int(MAX_SHORT_SECONDS)}s can't go to YouTube Shorts; cut it shorter"
    return ""


def parse_authorize_output(stdout: str) -> str:
    """The token JSON from what ``rclone authorize`` prints between its paste markers.

    Given a base64 config blob, rclone v1.60 answers in kind: base64 (URL-safe,
    unpadded) of ``{"token": "<token JSON>"}``. Plain token JSON (older form) is
    accepted too. Errors never echo the reply: it is a credential."""
    start = stdout.find(_PASTE_START)
    end = stdout.find(_PASTE_END)
    if start < 0 or end <= start:
        raise ValueError("rclone authorize printed no token")
    reply = stdout[start + len(_PASTE_START) : end].strip()
    if not reply.startswith("{"):
        try:
            padded = reply + "=" * (-len(reply) % 4)
            wrapper = json.loads(base64.urlsafe_b64decode(padded))
            reply = wrapper["token"]
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError("rclone authorize reply is not a token") from exc
    try:
        token = json.loads(reply)
    except (ValueError, TypeError) as exc:
        raise ValueError("rclone authorize reply is not a token") from exc
    if not isinstance(token, dict) or not token.get("refresh_token"):
        raise ValueError("rclone authorize reply has no refresh token")
    return reply


class RcloneDrive:
    """Read-only view of the request folder through an env-configured remote.

    The token travels only in the child's environment, never in argv or on
    disk, and the remote's scope is ``drive.readonly``: this reader cannot
    change or delete anything in Drive. ``client_id``/``client_secret`` are the
    Google client the token was issued to (the pipeline's own, so Google's
    per-project quota is ours alone); a sign-in saved without one keeps rclone's
    built-in client, which every rclone user shares."""

    def __init__(
        self,
        *,
        folder_id: str,
        token: str,
        client_id: str = "",
        client_secret: str = "",
        rclone: str = "rclone",
        runner: Callable = subprocess.run,
        download_timeout_s: float = 1800.0,
    ) -> None:
        self._folder_id = folder_id
        self._token = token
        self._client = (client_id, client_secret)
        self._rclone = rclone
        self._runner = runner
        self._download_timeout_s = download_timeout_s

    def _env(self) -> dict:
        prefix = f"RCLONE_CONFIG_{REMOTE.upper()}_"
        env = dict(os.environ)
        for key, value in (("TYPE", "drive"), ("SCOPE", "drive.readonly")):
            env[prefix + key] = value
        env[prefix + "TOKEN"] = self._token
        env[prefix + "ROOT_FOLDER_ID"] = self._folder_id
        if self._client[0]:
            env[prefix + "CLIENT_ID"], env[prefix + "CLIENT_SECRET"] = self._client
        return env

    def _run(self, *args: str, timeout: float = READ_TIMEOUT_S) -> str:
        try:
            result = self._runner(
                [self._rclone, *args],
                env=self._env(),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            if _THROTTLED.search(_text(getattr(exc, "stderr", None))):
                raise DriveReadError(_throttled_message(args[0])) from None
            raise DriveReadError(f"rclone {args[0]} could not run: {exc}") from None
        if result.returncode != 0:
            if _THROTTLED.search(result.stderr or ""):
                raise DriveReadError(_throttled_message(args[0]))
            tail = (result.stderr or "").strip().splitlines()[-1:] or ["no detail"]
            raise DriveReadError(f"rclone {args[0]} failed (exit {result.returncode}): {tail[0]}")
        return result.stdout

    def list_requests(self) -> list:
        try:
            entries = json.loads(
                self._run("lsjson", f"{REMOTE}:", "--files-only", "--max-depth", "1", *READ_FLAGS)
            )
        except ValueError:
            raise DriveReadError("rclone lsjson returned no JSON") from None
        return sorted(
            entry["Name"]
            for entry in entries
            if not entry.get("IsDir") and str(entry.get("Name", "")).endswith(".json")
        )

    def read_request(self, name: str) -> str:
        if "/" in name:
            raise DriveReadError(f"request name {name!r} is not a top-level file")
        return self._run("cat", f"{REMOTE}:{name}", *READ_FLAGS)

    def list_entries(self, suffix: str) -> list:
        """``[{"name", "mod_time"}]`` of the folder's top-level files ending in
        ``suffix`` (any case), by name. Read-only, like everything here."""
        try:
            entries = json.loads(
                self._run("lsjson", f"{REMOTE}:", "--files-only", "--max-depth", "1", *READ_FLAGS)
            )
        except ValueError:
            raise DriveReadError("rclone lsjson returned no JSON") from None
        return sorted(
            (
                {"name": str(entry["Name"]), "mod_time": str(entry.get("ModTime") or "")}
                for entry in entries
                if not entry.get("IsDir")
                and str(entry.get("Name", "")).lower().endswith(suffix.lower())
            ),
            key=lambda e: e["name"],
        )

    def list_tree(self, suffixes, max_depth: int = 3) -> list:
        """``[{"name", "path", "id", "mod_time", "size"}]`` (plus ``"md5Checksum"`` when
        Drive gives one) of the files under the
        folder, ``max_depth`` levels down, whose names end in one of ``suffixes``
        (any case), by path. Read-only, like everything here."""
        ends = tuple(s.lower() for s in suffixes)
        try:
            entries = json.loads(
                self._run(
                    "lsjson",
                    f"{REMOTE}:",
                    "-R",
                    "--files-only",
                    "--max-depth",
                    str(int(max_depth)),
                    "--hash",
                    *READ_FLAGS,
                )  # fmt: skip
            )
        except ValueError:
            raise DriveReadError("rclone lsjson returned no JSON") from None
        found = []
        for entry in entries:
            name = str(entry.get("Name", ""))
            if entry.get("IsDir") or not name.lower().endswith(ends):
                continue
            found.append(
                {
                    "name": name,
                    "path": str(entry.get("Path") or name),
                    "id": str(entry.get("ID") or ""),
                    "mod_time": str(entry.get("ModTime") or ""),
                    "size": int(entry.get("Size") or 0),
                    **(
                        {"md5Checksum": str(md5)}
                        if (md5 := (entry.get("Hashes") or {}).get("md5"))
                        else {}
                    ),
                }
            )
        return sorted(found, key=lambda e: e["path"])

    def download(self, file_id: str, dest_dir: Path) -> Path:
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        argv = ("backend", "copyid", f"{REMOTE}:", file_id, f"{dest_dir}/")
        self._run(*argv, timeout=self._download_timeout_s)
        files = [path for path in dest_dir.iterdir() if path.is_file()]
        if len(files) != 1:
            raise DriveReadError(f"download of {file_id} left {len(files)} files, expected 1")
        return files[0]


#: Local requests: ``<inbox>/<id>.json`` with its reel beside it as ``<id>.mp4``
#: (or ``.mov``/``.m4v``). ``journal-day --apply --reel-video`` drops them; the
#: same hourly ``day-reels --apply`` handles them as it handles Drive's, so a
#: reel rendered on this machine needs no upload and no hand scheduling.
LOCAL_PREFIX = "local:"
_LOCAL_VIDEO_SUFFIXES = (".mp4", ".mov", ".m4v")


class LocalInbox:
    """The request folder on this machine, read like :class:`RcloneDrive`."""

    def __init__(self, folder: Path) -> None:
        self._folder = Path(folder)

    def list_requests(self) -> list:
        if not self._folder.is_dir():
            return []
        return sorted(
            LOCAL_PREFIX + path.name
            for path in self._folder.iterdir()
            if path.is_file() and path.suffix == ".json" and not path.name.startswith(".")
        )

    def _path(self, name: str) -> Path:
        bare = name[len(LOCAL_PREFIX) :] if name.startswith(LOCAL_PREFIX) else name
        if "/" in bare or "\\" in bare or bare.startswith("."):
            raise DriveReadError(f"request name {name!r} is not a top-level file")
        return self._folder / bare

    def read_request(self, name: str) -> str:
        try:
            return self._path(name).read_text(encoding="utf-8")
        except OSError as exc:
            raise DriveReadError(f"local request {name} unreadable: {exc}") from None

    def download(self, file_id: str, dest_dir: Path) -> Path:
        if not _DRIVE_ID.fullmatch(file_id):
            raise DriveReadError(f"local reel id {file_id!r} is malformed")
        for suffix in _LOCAL_VIDEO_SUFFIXES:
            source = self._folder / f"{file_id}{suffix}"
            if source.is_file():
                dest_dir = Path(dest_dir)
                dest_dir.mkdir(parents=True, exist_ok=True)
                target = dest_dir / source.name
                shutil.copyfile(source, target)
                return target
        raise DriveReadError(f"local reel {file_id} is not in {self._folder}")

    def fetch_photo_reel(self, file_id: str, dest_dir: Path) -> Path:
        """Copy a photo reel's folder (its plan and developed stills) into
        ``dest_dir`` and return the copy. Raises ``ReelPlanError`` when it is not there."""
        from ..pipeline.photos.reel_plan import ReelPlanError

        if not _DRIVE_ID.fullmatch(file_id):
            raise ReelPlanError(f"local reel id {file_id!r} is malformed")
        source = self._folder / f"{file_id}{PHOTO_REEL_SUFFIX}"
        if not source.is_dir():
            raise ReelPlanError(
                f"photo reel {file_id} has no plan folder in {self._folder}: a photo reel renders "
                "only from the reel-plan.json journal-day wrote before the Approve"
            )
        target = Path(dest_dir) / source.name
        if target.exists():
            shutil.rmtree(target)
        # Contents only, never permission bits: the hourly drain runs with
        # RestrictSUIDSGID=yes, so copying the inbox folder's setgid bit (copytree's
        # copystat) is refused with EPERM and the reel is never rendered (2026-12-09).
        for folder, _dirs, files in os.walk(source):
            here = target / Path(folder).relative_to(source)
            here.mkdir(parents=True, exist_ok=True)
            for name in files:
                shutil.copyfile(Path(folder) / name, here / name)
        return target


def _local_request_doc(
    *,
    reel_id: str,
    caption: str,
    recording_date: str,
    journal_url: str,
    title_card: Optional[str] = None,
    country: str = "",
    quote: str = "",
    quote_source: Optional[dict] = None,
    place: str = "",
    at: Optional[str] = None,
    photo_post_at: Optional[str] = None,
    approved_in_chat: Optional[str] = None,
    sights: str = "",
    shots: Optional[list] = None,
    quote_shot: str = "",
    platforms: Optional[list] = None,
    preview_inputs_sha256: str = "",
) -> dict:
    doc = {
        "schema": REQUEST_SCHEMA,
        "video_file_id": reel_id,
        "caption": caption,
        "recording_date": recording_date,
        "journal_url": journal_url,
    }
    if title_card is not None:
        doc["title_card"] = title_card
    if country.strip():
        doc["country"] = country.strip()
    if quote.strip():
        doc["quote"] = quote.strip()
        if quote_source is not None:
            doc["quote_source"] = quote_source
    if sights.strip():
        doc["sights"] = " ".join(sights.split())
    if shots:
        doc["shots"] = list(shots)
    if quote_shot.strip():
        doc["quote_shot"] = " ".join(quote_shot.split())
    if place.strip():
        doc["place"] = place.strip()
    if at is not None:
        doc["at"] = at
    if photo_post_at is not None:
        try:
            day_reel_schedule.owner_stated_time(photo_post_at)
        except ValueError as exc:
            raise ValueError(f"{reel_id}.json: photo_post_at {exc}") from None
        doc["photo_post_at"] = photo_post_at
    if approved_in_chat is not None:
        doc["approved_in_chat"] = approved_in_chat
    if platforms is not None:
        doc["platforms"] = list(platforms)
    if preview_inputs_sha256:
        doc["preview_inputs_sha256"] = preview_inputs_sha256
    return doc


def drop_local_request(inbox: Path, video: Path, *, reel_id: str, **fields) -> Path:
    """Put a reel and its request in the local inbox for the next ``day-reels``
    run. It goes to every platform (Facebook, Instagram, YouTube) unless
    ``platforms`` names fewer, and opens with its Day N card; ``title_card`` only changes the words. ``place``,
    ``at`` and ``photo_post_at`` (the owner's word on when the day's photo post
    went live, for one posted from a browser) go into the request as given. The
    video is copied first and the request written last, atomically, so a run
    never sees a request without its whole reel. Returns the request's path.
    Raises ``ValueError`` for a request ``parse_request`` would refuse, or a
    ``photo_post_at`` that is not a time with a UTC offset. ``approved_in_chat`` (the
    owner's chat approval, ``day_reel_gate.CHAT_EVIDENCE``) rides in the request and is
    recorded with the reel's rows when it is queued; a line in any other form refuses."""
    video = Path(video)
    if video.suffix.lower() not in _LOCAL_VIDEO_SUFFIXES or not video.is_file():
        raise ValueError(f"{video}: not a reel video file (.mp4, .mov or .m4v)")
    doc = _local_request_doc(reel_id=reel_id, **fields)
    name = f"{reel_id}.json"
    parse_request(name, json.dumps(doc))  # refuse here, not an hour from now
    inbox = Path(inbox)
    inbox.mkdir(parents=True, exist_ok=True)
    request = inbox / name
    if request.exists():
        raise ValueError(f"{request} already exists: that reel was already handed over")
    shutil.copyfile(video, inbox / f"{reel_id}{video.suffix.lower()}")
    _write_json(request, doc)
    return request


def _same_hand_over(request: Path, folder: Path, doc: dict, plan: Path, stills_dir: Path) -> bool:
    """True when ``request`` and ``folder`` already hold exactly this hand-over: the
    same request, the same plan bytes and every still byte for byte."""
    from ..pipeline.photos.reel_plan import PLAN_NAME, load_plan, sha256_file

    try:
        if json.loads(request.read_text(encoding="utf-8")) != doc:
            return False
        if sha256_file(folder / PLAN_NAME) != sha256_file(plan):
            return False
        return all(
            sha256_file(folder / entry["file"]) == sha256_file(Path(stills_dir) / entry["file"])
            for entry in load_plan(plan)["stills"]
        )
    except (OSError, ValueError, KeyError):
        return False


def drop_local_photo_reel(
    inbox: Path,
    plan: Path,
    stills_dir: Path,
    *,
    reel_id: str,
    state_dir: Optional[Path] = None,
    **fields,
) -> Path:
    """Put a photo reel's plan and the developed stills it names in the local inbox
    (``<reel id>.photo-reel/``), then its request, which pins the plan by sha256
    (``reel_plan_sha256``). The plan is checked first (its stills present and
    matching), so a bad plan is refused here, before the Approve, not an hour after
    it. The plan's quote is the request's quote. Same fields and refusals as
    :func:`drop_local_request`. Returns the request's path.

    A day run again hands the same reel over again. An identical hand-over is kept as
    it is (nothing rewritten). A changed one replaces the old when day-reels has not
    taken the reel yet (``state_dir``: its ledger holds no line for it); once it has
    (queued, refused) or when ``state_dir`` is not given to ask, it is refused."""
    from ..pipeline.photos.reel_plan import (
        PLAN_NAME,
        ReelPlanError,
        load_plan,
        sha256_file,
        verify_stills,
    )

    try:
        doc_plan = load_plan(plan)
        verify_stills(doc_plan, stills_dir)
    except ReelPlanError as exc:
        raise ValueError(str(exc)) from None
    shown = reel_quote.shown_text(fields.get("quote") or "", fields.get("quote_source"))
    if shown != doc_plan["quote"]:
        raise ValueError(f"the reel's quote {shown!r} is not the plan's {doc_plan['quote']!r}")
    doc = _local_request_doc(reel_id=reel_id, **fields)
    doc["reel_plan_sha256"] = sha256_file(plan)
    name = f"{reel_id}.json"
    parse_request(name, json.dumps(doc))
    inbox = Path(inbox)
    inbox.mkdir(parents=True, exist_ok=True)
    request = inbox / name
    folder = inbox / f"{reel_id}{PHOTO_REEL_SUFFIX}"
    if request.exists():
        if _same_hand_over(request, folder, doc, plan, stills_dir):
            return request
        taken = (
            state_dir is None
            or (Path(state_dir) / "requests" / f"{_key(LOCAL_PREFIX + name)}.json").exists()
        )
        if taken:
            raise ValueError(f"{request} already exists: that reel was already handed over")
    staging = Path(tempfile.mkdtemp(prefix=f".{folder.name}.", dir=inbox))
    try:
        shutil.copyfile(plan, staging / PLAN_NAME)
        for entry in doc_plan["stills"]:
            shutil.copyfile(Path(stills_dir) / entry["file"], staging / entry["file"])
        if folder.exists():
            shutil.rmtree(folder)
        os.replace(staging, folder)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    _write_json(request, doc)
    return request


def _text(raw) -> str:
    """``TimeoutExpired.stderr`` is bytes even under ``text=True``; None when nothing was read."""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return raw or ""


def _throttled_message(command: str) -> str:
    return (
        f"Google is throttling Drive reads (rclone {command} hit the API rate limit); "
        "the next hourly run retries"
    )


@contextmanager
def no_gpu_lock() -> Iterator[None]:
    yield


@contextmanager
def shared_gpu_lock(wait_s: float = 0.0) -> Iterator[None]:
    """The host's shared GPU lock, tried once by default; raises ``GpuLockBusyError`` while it
    is held (the request stays pending, ``held``, for the next run). Never waits: a render holds
    the lock for hours, and day-reels runs ahead of dispatch-queue in the same cron tick, so a
    wait here only delayed social posting. A day reel posts today, so it ranks as posting now:
    it never yields to a waiting render whose video posts later."""
    fd, path = acquire_gpu_lock(
        wait_s=wait_s, post_at=datetime.now(timezone.utc).isoformat(), label="day reel"
    )
    try:
        yield
    finally:
        release_gpu_lock(fd, path)


def _default_privacy_reporter() -> dict:
    from ..pipeline.photos.face_filter import attestable_privacy_classes

    return attestable_privacy_classes()


#: The site, burned small at the bottom right of every day reel for its whole length.
SITE_TEXT = WEBSITE_TEXT
#: Platform safe zone for burned text: ``reel_safe_zone.ZONE``, what the interfaces
#: of Facebook, Instagram and YouTube (a day reel posts to all three) cover on an
#: organic reel: top 13 %, bottom 22.9 %, sides 6 %, and the button column as steps
#: down the right. At 1080x1920 that is x 65..1015, y 250..1480, and nothing right of
#: x 936 below y 499, of x 880 below y 1040, of x 850 below y 1130. Every burned
#: element (title card, flag, place, site, quote) is placed from it and checked by
#: :func:`check_text_boxes`, and the whole
#: filter graph by ``reel_safe_zone.check_filter_graph``, before any encode.
#: Place and site lines: same size (the site is never smaller than the place line),
#: each on the quote's black backing box, the site on the zone's bottom edge with
#: the place line stacked just above it, both right-aligned to the zone.
_SITE_FONT_SIZE = 0.045
_BOX_PAD_EM = 0.2  # backing-box padding, in font sizes (the quote's)
#: Outline and shadow (pixels) of the site, the place line and the title card.
_SITE_OUTLINE, _PLACE_OUTLINE, _TITLE_OUTLINE = (2, 2), (3, 2), (4, 3)
#: Under this size (share of ``min(w, h)``) a long place goes on two lines.
_PLACE_ONE_LINE_MIN = 0.04
_STACK_GAP_PX = 8 / 1920  # gap between the stacked boxes, share of the height


#: The opening title card: the journey's flag over the day's title, for the
#: first seconds of every day reel. It can't be turned off (owner, R26).
TITLE_CARD_SECONDS = 3.0
MAX_TITLE_CARD_CHARS = 40
#: The flag is the country's own flag picture, stored with this package: one PNG per ISO 3166-1
#: alpha-2 code in :data:`FLAGS_DIR` (the Noto Color Emoji flags, see its ``NOTICE.md``), looked
#: up by :func:`flag_code`. No font and no text shaping are needed on the host, so a posting
#: machine without an emoji font still draws it. No country is listed here, so any trip's
#: country gets its flag. No country, or one with no known code or no picture: no flag.
FLAGS_DIR = Path(__file__).resolve().parent / "flags"
_FLAG_W = 0.24  # the flag's width, as a fraction of the frame width
_FLAG_TOP = 0.26  # flag's top edge, as a fraction of the frame height
_SAFE_FILTER_PATH = re.compile(r"[A-Za-z0-9_./-]+")
_TITLE_FONT_SIZE = 0.085
#: The sights card's words (a request's ``"sights"``): one line as given, wrapped on
#: the card like any title, never shrunk under the card's size.
MAX_SIGHTS_CHARS = 60
#: The place line (a request's ``"place"``): one line above the site, sharing its
#: right edge, so it grows leftward and never runs into it.
_PLACE_FONT_SIZE = 0.045
#: About 0.6 em per character: the quote's line-length estimate.
_PLACE_EM_WIDTH = 0.6
#: The quote (a request's ``"quote"``): faded in where the title card was, once
#: it has gone, so the two never stack and the scenery is clear again after.
MAX_QUOTE_CHARS = 90
QUOTE_GAP_SECONDS = 0.5
QUOTE_SECONDS = 5.0
_QUOTE_FADE_SECONDS = 0.8
#: The quote is never drawn smaller than this share of ``min(w, h)`` (the place
#: line is 0.045); a quote that cannot fit at it is refused, never shrunk.
_QUOTE_MIN_FONT_SIZE = 0.05
#: Widest a quote line may get, centred: inside both side margins the site keeps
#: clear of the like/comment/share column.
_QUOTE_MAX_WIDTH = 0.62
_QUOTE_MAX_LINES = 5
#: Line pitch (in font sizes): taller than a padded box, so the boxes never overlap.
_QUOTE_LINE_PITCH = 1.75
#: Scrim behind the quote: black at the smallest opacity from the floor up that
#: gives white text :data:`_QUOTE_MIN_CONTRAST` over the measured background.
_QUOTE_SCRIM_FLOOR = 0.45
_QUOTE_SCRIM_CAP = 0.85
_QUOTE_MIN_CONTRAST = 4.5  # WCAG AA, normal text
#: Share of the quote-region pixels the background luma is read at (a bright
#: patch counts, not just the average), and frames sampled per second.
_QUOTE_LUMA_PERCENTILE = 95
_QUOTE_LUMA_FPS = 2
#: Where the quote may sit: its box starts no higher than this share of the frame
#: (below both platforms' top bars) and ends above the place line and the site.
#: Candidate boxes slide down the safe zone in steps of this share of the height.
_QUOTE_TOP_STEP = 0.005
#: Scene detail is read on a frame scaled to this many columns by rows.
_QUOTE_SCAN_COLS = 108
_QUOTE_SCAN_ROWS = 192
#: Most scene detail a quote may sit on: the Sobel edge strength (0-255) of the
#: busiest row of its box, averaged across the box width, worst sampled frame.
#: Calibrated on the Day 18 Dooey Beach clip (3840x2160, scanned at 108x192, worst
#: frame of the 5 s quote window): cirrus sky scored 92, plain wet sand with foam
#: 118, the mountain ridge 204 and the breaking surf 184. 140 sits between the
#: sky/sand and the ridge/surf.
_QUOTE_MAX_DETAIL = 140
#: What a reel is of: the COCO classes the subject detector looks for (person, and
#: the animals 14-23, bird to giraffe), read from the privacy blur's own COCO model
#: (``drive.person_model_*``). No burned text ever covers one: the place and site
#: stack, the title card and the quote each move off every box it finds while they
#: are shown (:func:`plan_text_layout`).
_SUBJECT_CLASSES = frozenset({0, *range(14, 24)})
_SUBJECT_CONF = 0.25
_SUBJECT_IOU = 0.45
_SUBJECT_INFER = 640
#: Frames read a second for the detector: dense enough that, with the samples either
#: side of a line's seconds included (``reel_subject.hull``), a sheep walking through a
#: gap between two samples is still inside the box (owner, 2026-12-05).
_SUBJECT_FPS = 5
_SUBJECT_SCAN_W = 540  # frames are read this wide for the detector
#: Clearance kept round each subject box, as a share of the frame's side.
_SUBJECT_MARGIN = 0.01
_DAY_ANCHOR = re.compile(r"#day-([1-9][0-9]{0,2})$")


def reel_date_label(recording_date: str) -> str:
    """The day named by its date for the card, title and comment (``Wed 25 Nov 2026``)."""
    return day_date_label(recording_date)


def day_of(link: str) -> str:
    """``Day N`` from the journal day link's ``#day-N``; ``ValueError`` for none."""
    match = _DAY_ANCHOR.search(link or "")
    if not match:
        raise ValueError(f"the journal link {link!r} names no day (#day-N)")
    return f"Day {match[1]}"


def title_card_text(request: "DayReelRequest", link: str) -> str:
    """The title card's words: the day's sights when the request names them (owner,
    2026-12-06: "Assaranca Waterfall and Granny's Pass with the Irish flag instead of
    day 21"; the day then leads the title and descriptions), else the day's date
    (``Wed 25 Nov 2026``, owner 2026-12-08: no more "Day N" on anything shown), or the
    request's own words when they name that same day by its date or ``Day N`` as the
    owner typed it. Raises ``ValueError`` for a link with no ``#day-N`` (the internal key),
    or words that don't name the day (owner, R26)."""
    day = day_of(link)
    label = reel_date_label(request.recording_date)
    if request.sights:
        return request.sights
    if request.title_card is None:
        return label or day
    names = [rf"\b{day}(?![0-9])"] + ([re.escape(label)] if label else [])
    if not any(re.search(n, request.title_card, re.IGNORECASE) for n in names):
        raise ValueError(f"title_card {request.title_card!r} does not name {label or day}")
    return request.title_card


# The reel's sound when the render re-encodes it (reel_audio fix): AAC at the
# rate the platforms keep for short-form uploads.
REEL_AUDIO_BITRATE = "192k"


class FlagUnavailableError(RuntimeError):
    """The country has a flag but this install cannot draw it (the stored flag pictures are
    missing or unreadable, or Pillow is absent): the reel is held, never sent without its flag."""


def flag_code(country: Optional[str]) -> Optional[str]:
    """The ISO 3166-1 alpha-2 code of ``country`` -- a two-letter code as given, or a name the
    shared country table knows (``journal_day.regions.country_code``) -- else ``None`` (no flag,
    never another country's)."""
    text = (country or "").strip()
    if not text:
        return None
    if re.fullmatch(r"[A-Za-z]{2}", text):
        return text.upper()
    from gomoveshift.journal_day.regions import country_code

    code = country_code(text)
    if not code:
        logger.warning("day reel flag: no ISO code known for country %r: no flag", text)
    return code or None


def _flag_path(code: str) -> Optional[Path]:
    """The stored picture of ``code``'s flag, or ``None`` when there is none (a code with no
    flag). Raises :class:`FlagUnavailableError` when the stored pictures are missing altogether,
    so a broken install holds the reel rather than dropping every flag."""
    if not re.fullmatch(r"[A-Z]{2}", code):
        raise ValueError(f"not an ISO 3166-1 alpha-2 code: {code!r}")
    if not FLAGS_DIR.is_dir() or not any(FLAGS_DIR.glob("??.png")):
        raise FlagUnavailableError(f"the stored flag pictures are missing ({FLAGS_DIR})")
    path = FLAGS_DIR / f"{code}.png"
    return path if path.is_file() else None


def _flag_image(code: str):
    """``code``'s stored flag as an RGBA image, or ``None`` when it has none."""
    path = _flag_path(code)
    if path is None:
        return None
    try:
        from PIL import Image
    except ImportError:
        raise FlagUnavailableError("Pillow is not installed, so no flag can be drawn") from None
    try:
        with Image.open(path) as image:
            return image.convert("RGBA")
    except OSError as exc:
        raise FlagUnavailableError(
            f"the stored flag {path.name} could not be read: {exc}"
        ) from None


def flag_render_problem() -> Optional[str]:
    """What stops this install (this interpreter) drawing a day reel's flag, or ``None`` when it
    can. Opens one stored flag picture, so the probe names no country. ``health check`` rule 22
    raises it before any reel is held for it (:func:`check_flag` holds a reel whose flag this
    install cannot draw)."""
    try:
        pictures = sorted(FLAGS_DIR.glob("??.png")) if FLAGS_DIR.is_dir() else []
        if not pictures:
            return f"the stored flag pictures are missing ({FLAGS_DIR})"
        _flag_image(pictures[0].stem)
    except FlagUnavailableError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 -- any failure to draw is the finding
        return f"drawing a flag failed: {type(exc).__name__}: {exc}"
    return None


def check_flag(country: Optional[str]) -> Optional[str]:
    """The flag code ``country`` gets, or ``None`` for no flag (no country, no known code, or a
    code with no stored flag). Raises :class:`FlagUnavailableError` when the country has a flag
    this install cannot draw."""
    code = flag_code(country)
    if code is None:
        return None
    if _flag_image(code) is None:
        logger.warning("day reel flag: %s (%r) has no stored flag: no flag", code, country)
        return None
    return code


def draw_flag(country: Optional[str], directory: Path) -> Optional[Path]:
    """``country``'s flag as ``<directory>/flag-<CODE>.png`` for the title card, or ``None`` when
    it gets none (:func:`check_flag`)."""
    code = check_flag(country)
    if code is None:
        return None
    path = Path(directory) / f"flag-{code}.png"
    _flag_image(code).save(path)
    return path


def _text_width(text: str, px: float) -> float:
    """``text``'s width in pixels at ``px`` in the burn's own font, as the safe-zone
    guard measures it (a little wide, never narrow)."""
    try:
        return reel_safe_zone._pillow_measure(FONT_PATH, px, text)[0]
    except reel_safe_zone.SafeZoneError:  # no font to measure with: about 0.75 em a character
        return 0.75 * px * max(len(text), 1)


def _text_height(px: float) -> float:
    """One line's height in pixels at ``px``, as the safe-zone guard measures it."""
    try:
        return reel_safe_zone._pillow_measure(FONT_PATH, px, "")[1]
    except reel_safe_zone.SafeZoneError:
        return px * 1.2


def _readable(size: float, frame: Tuple[int, int]) -> bool:
    """True when a line at ``size`` (share of ``min(w, h)``) is at or above both
    floors: ``reel_safe_zone.TEXT_MIN`` and the measured ``reel_safe_zone.LINE_MIN``."""
    if size < reel_safe_zone.TEXT_MIN:
        return False
    return _text_height(min(frame) * size) >= reel_safe_zone.min_line_px(*frame) - 0.5


def _fit(text: str, largest: float, room_px: float, frame: Tuple[int, int]) -> float:
    """The largest size (share of ``min(w, h)``, 4 decimals, at most ``largest``)
    at which ``text`` measures no wider than ``room_px``."""
    per_px = _text_width(text, 1000) / 1000
    fit = room_px / (max(per_px, 1e-6) * min(frame))
    size = math.floor(min(largest, fit) * 10000) / 10000
    # The guard measures at the whole-pixel size the font is drawn at, so the scaled
    # estimate can come out a pixel or two wide: step down until it truly fits.
    while size > 0 and _text_width(text, min(frame) * size) > room_px:
        size = round(size - 0.0001, 4)
    return size


def _margin(size: float, frame: Tuple[int, int], outline: Tuple[int, int]) -> Tuple[int, int]:
    """``(box padding, ink past the text box)`` in pixels for a line at ``size``:
    its backing box's padding, then that plus its outline and shadow."""
    pad = max(2, round(min(frame) * size * _BOX_PAD_EM))
    return pad, pad + outline[0] + outline[1]


def _backing(size: float, frame: Tuple[int, int], outline: Tuple[int, int]) -> str:
    """A line's outline, shadow and black backing box (the quote's floor opacity)."""
    border, shadow = outline
    return (
        f":borderw={border}:bordercolor=black@0.7"
        f":shadowcolor=black@0.5:shadowx={shadow}:shadowy={shadow}"
        f":box=1:boxcolor=black@{_QUOTE_SCRIM_FLOOR:g}:boxborderw={_margin(size, frame, outline)[0]}"
    )


def _ink_box(x, y, text_w, size, frame, outline) -> Tuple[int, int, int, int]:
    """``(x, y, w, h)`` a line drawn at ``x, y`` covers: as the guard measures it."""
    pad, _ = _margin(size, frame, outline)
    grow = pad + outline[0]
    h = _text_height(min(frame) * size)
    return (
        math.floor(x - grow),
        math.floor(y - grow),
        math.ceil(text_w + 2 * grow + outline[1]),
        math.ceil(h + 2 * grow + outline[1]),
    )


@dataclass(frozen=True)
class TextLayout:
    """Where each burned element sits on one reel, chosen from its footage by
    :func:`plan_text_layout` so no text covers the subject (owner, 2026-12-05: the
    place line and the title sat over the sheep). The defaults are the old fixed
    places: the flag and title at :data:`_FLAG_TOP`, centred; the place line over the
    site on the zone's bottom edge, right-aligned; the quote centred where the flag sat.

    ``title_top`` is the flag's top (the title's with no flag), in pixels; ``stack_lift``
    raises the place-over-site stack that many pixels off the zone's bottom edge.
    ``title_lines``/``place_lines`` empty: the element's own lines (one line for a title,
    :func:`place_lines` for a place). ``title_beside`` puts the flag left of the title
    instead of over it, so the card is one row high. ``quote_width`` is the share of the
    frame width a quote line may fill (narrower wraps it to more lines)."""

    title_top: Optional[int] = None
    title_lines: Tuple[str, ...] = ()
    title_align: str = "centre"
    title_beside: bool = False
    stack_lift: int = 0
    stack_align: str = "right"
    place_lines: Tuple[str, ...] = ()
    quote_top: Optional[int] = None
    quote_width: float = _QUOTE_MAX_WIDTH
    quote_align: str = "centre"
    #: When one stack position cannot clear the whole reel's subject, the stack moves
    #: between time segments: ``(start, end, layout)`` per segment (``end`` ``None``:
    #: to the reel's end), each ``layout`` carrying that segment's ``stack_lift``,
    #: ``stack_align`` and ``place_lines``; the fields above are the first segment's.
    #: Empty: one position the whole reel.
    stack_segments: Tuple[Tuple[float, Optional[float], "TextLayout"], ...] = ()
    #: ``(start, end)`` seconds a plan is checking the stack's rows against (the title
    #: card's, the quote's): only the segments on screen then count. ``None``: all.
    stack_window: Optional[Tuple[float, float]] = None


def _lay(layout: Optional["TextLayout"], lift: int = 0, **more) -> "TextLayout":
    """``layout`` (default: the usual places), with the stack raised ``lift`` pixels
    and ``more`` fields set when given: the callers that pass a bare ``lift`` or
    ``title_top`` (:func:`choose_stack_lift`, :func:`choose_title_top`) and those that
    pass a whole :class:`TextLayout` share one geometry."""
    layout = layout or TextLayout()
    if lift:
        layout = replace(layout, stack_lift=int(lift))
    more = {k: v for k, v in more.items() if v is not None}
    return replace(layout, **more) if more else layout


#: Alignments a block may take, its usual one first.
_TITLE_ALIGNS = ("centre", "left", "right")
_STACK_ALIGNS = ("right", "left", "centre")
_QUOTE_ALIGNS = ("centre", "left", "right")
#: Line widths a quote may wrap to (share of the frame width), widest first: a
#: narrower quote fits beside a subject. Its size never changes.
_QUOTE_WIDTHS = (_QUOTE_MAX_WIDTH, 0.5, 0.4)
#: A block moved less than this share of the height from its usual place counts as
#: staying put, so its usual alignment and line count win among those nearby.
_BAND_NEAR = 0.05


def title_font_size(title: str, frame: Tuple[int, int] = (1080, 1920)) -> float:
    """The title's font size as a share of ``min(w, h)``: :data:`_TITLE_FONT_SIZE`,
    shrunk for a long title so it stays within the safe zone's width where the card
    usually sits (centred, beside the top of the button column). Raises
    ``ValueError`` when that would be under ``reel_safe_zone.TEXT_MIN`` (unreadable)."""
    return _title_geometry(title, frame, None, TextLayout())["size"]


def title_lines_size(
    lines: Tuple[str, ...],
    frame: Tuple[int, int] = (1080, 1920),
    beside: int = 0,
    span: Optional[int] = None,
) -> float:
    """The size every line of a title on ``lines`` is drawn at: :func:`title_font_size`'s
    rule, the longest line deciding, in ``span`` pixels (default: the zone's width)
    less ``beside`` pixels (a flag beside the title)."""
    area = reel_safe_zone.zone(*frame)
    span = area.inner_width if span is None else span
    room = span - 2 * _margin(_TITLE_FONT_SIZE, frame, _TITLE_OUTLINE)[1] - beside
    size = min(_fit(line, _TITLE_FONT_SIZE, room, frame) for line in lines)
    if not _readable(size, frame):
        raise ValueError(
            f"title card {' '.join(lines)!r} is too long to read on the reel; shorten it"
        )
    return size


def title_split(title: str) -> Tuple[str, ...]:
    """``title`` on two lines split at the word that balances them (one word: one line)."""
    words = title.split()
    if len(words) < 2:
        return (title,)
    cut = min(
        range(1, len(words)),
        key=lambda c: max(len(" ".join(words[:c])), len(" ".join(words[c:]))),
    )
    return (" ".join(words[:cut]), " ".join(words[cut:]))


def sights_card_lines(sights: str, frame: Tuple[int, int] = (1080, 1920)) -> Tuple[str, ...]:
    """The sights card's lines: one, or two split at the balancing word
    (:func:`title_split`), the first shape readable at the card's size. ``ValueError``
    when neither is (the card is never shrunk under the readable floor)."""
    sights = " ".join(sights.split())
    for lines in ((sights,), title_split(sights)):
        try:
            title_lines_size(lines, frame)
            return lines
        except ValueError:
            continue
    raise ValueError(f"title card {sights!r} is too long to read on the reel; shorten it")


def _title_x(title: str, frame: Tuple[int, int]) -> int:
    """The title's left edge: centred in the safe zone, measured in the burn's font."""
    area = reel_safe_zone.zone(*frame)
    width = _text_width(title, min(frame) * title_font_size(title, frame))
    return round(area.left + (area.inner_width - width) / 2)


def _row_pitch(size: float, frame: Tuple[int, int], outline: Tuple[int, int]) -> int:
    """Pixels from one line's top to the next's, their boxes edge to edge."""
    pad, _ = _margin(size, frame, outline)
    return math.ceil(_text_height(min(frame) * size) + 2 * (pad + outline[0]) + outline[1])


def _block_x(text_w: float, align: str, frame: Tuple[int, int], ink: int, right: int) -> int:
    """A line's left edge: on the zone's left edge, ending at ``right`` (both inside
    its ``ink``), or centred between them (``right``: the zone's right edge, or left
    of the button column on a row beside it)."""
    area = reel_safe_zone.zone(*frame)
    if align == "left":
        return area.left + ink
    if align == "right":
        return math.floor(right - ink - text_w)
    return round((area.left + right - text_w) / 2)


def _title_geometry(
    title: str,
    frame: Tuple[int, int],
    flag: Optional[Tuple[int, int]],
    layout: "TextLayout",
) -> dict:
    """``{"size", "lines": [(line, x, y, text_w)], "flag": (x, y, w, h) | None}`` of the
    title card on ``layout`` (``flag``: the flag's drawn ``(w, h)``)."""
    width, height = frame
    lines = layout.title_lines or (title,)
    area = reel_safe_zone.zone(*frame)
    top = round(height * _FLAG_TOP) if layout.title_top is None else layout.title_top
    if flag is not None and layout.title_beside:
        return _title_beside_flag(lines, frame, flag, layout.title_align, top)
    below_flag = 0 if flag is None else flag[1] + round(height * 0.025)
    # The card stays left of the button column at its own height (measured at its
    # largest size, so a smaller one stays clear too).
    most = _row_pitch(_TITLE_FONT_SIZE, frame, _TITLE_OUTLINE) * len(lines)
    right = area.right_at(
        top + below_flag + most + _margin(_TITLE_FONT_SIZE, frame, _TITLE_OUTLINE)[1]
    )
    size = title_lines_size(lines, frame, span=right - area.left)
    px = min(frame) * size
    ink = _margin(size, frame, _TITLE_OUTLINE)[1]
    pitch = _row_pitch(size, frame, _TITLE_OUTLINE)
    flag_box = None
    if flag is not None:
        if layout.title_align == "left":
            fx = area.left
        elif layout.title_align == "right":
            fx = right - flag[0]
        else:  # over the title's centre
            fx = (area.left + right - flag[0]) // 2
        flag_box = (fx, top, flag[0], flag[1])
        top += below_flag
    rows = []
    for i, line in enumerate(lines):
        text_w = _text_width(line, px)
        x = _block_x(text_w, layout.title_align, frame, ink, right)
        rows.append((line, x, top + i * pitch, text_w))
    return {"size": size, "lines": rows, "flag": flag_box}


def _title_beside_flag(lines, frame, flag, align: str, top: int) -> dict:
    """:func:`_title_geometry` with the flag left of the title lines, the row aligned
    in the safe zone and the lines centred down the flag's height."""
    area = reel_safe_zone.zone(*frame)
    gap = round(frame[0] * 0.02)
    most = _row_pitch(_TITLE_FONT_SIZE, frame, _TITLE_OUTLINE) * len(lines)
    low = top + max(flag[1], most) + _margin(_TITLE_FONT_SIZE, frame, _TITLE_OUTLINE)[1]
    right = area.right_at(low)  # left of the button column at the row's height
    size = title_lines_size(lines, frame, flag[0] + gap, right - area.left)
    px = min(frame) * size
    ink = _margin(size, frame, _TITLE_OUTLINE)[1]
    widths = [_text_width(line, px) for line in lines]
    row_w = flag[0] + gap + 2 * ink + max(widths)
    pitch = _row_pitch(size, frame, _TITLE_OUTLINE)
    if align == "left":
        fx = area.left
    elif align == "right":
        fx = math.floor(right - row_w)
    else:
        fx = round((area.left + right - row_w) / 2)
    first = top + max(0, (flag[1] - pitch * (len(lines) - 1) - round(_text_height(px))) // 2)
    x = fx + flag[0] + gap + ink
    rows = [(line, x, first + i * pitch, w) for i, (line, w) in enumerate(zip(lines, widths))]
    return {"size": size, "lines": rows, "flag": (fx, top, flag[0], flag[1])}


def _title_boxes(title, frame, flag, layout) -> dict:
    """``{"flag": box, "title": box}`` (``(x, y, w, h)``) the title card covers."""
    geo = _title_geometry(title, frame, flag, layout)
    boxes = [_ink_box(x, y, w, geo["size"], frame, _TITLE_OUTLINE) for _, x, y, w in geo["lines"]]
    out = {"title": _union(boxes)}
    if geo["flag"] is not None:
        out["flag"] = geo["flag"]
    return out


def _union(boxes) -> Tuple[int, int, int, int]:
    """The ``(x, y, w, h)`` round several ``(x, y, w, h)`` boxes."""
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)
    return x0, y0, x1 - x0, y1 - y0


def title_card_filter(
    title: str,
    flag: Optional[Path] = None,
    frame: Tuple[int, int] = (1080, 1920),
    top: Optional[int] = None,
    layout: Optional["TextLayout"] = None,
) -> str:
    """The filters that show ``flag`` (a :func:`draw_flag` image; none when ``None``) and
    ``title`` for :data:`TITLE_CARD_SECONDS`, where ``layout`` puts them (default:
    centred in the upper third, clear of both platforms' top bars). With a flag the
    chain starts from the video's ``[in]`` pad. ``top`` moves the card's top edge
    there (:func:`choose_title_top`)."""
    layout = _lay(layout, title_top=None if top is None else int(top))
    on = f"enable='lt(t,{TITLE_CARD_SECONDS:g})'"
    usual = layout.title_top is None and not layout.title_lines and layout.title_align == "centre"
    usual = usual and not layout.title_beside
    parts = []
    flag_size = None
    if flag is not None:
        if not _SAFE_FILTER_PATH.fullmatch(str(flag)):
            raise ValueError(f"flag image path {flag} is not safe in a filter")
        from PIL import Image

        with Image.open(flag) as image:
            aspect = image.height / image.width
        flag_w = max(2, round(frame[0] * _FLAG_W / 2) * 2)
        flag_size = (flag_w, max(2, round(flag_w * aspect)))
    geo = _title_geometry(title, frame, flag_size, layout)
    if flag is not None:
        fx, fy, fw, fh = geo["flag"]
        x, y = (str(fx), f"'H*{_FLAG_TOP:g}'") if usual else (str(fx), str(fy))
        parts.append(
            f"movie='{flag}',scale={fw}:{fh}[gmsflag];[in][gmsflag]overlay=x={x}:y={y}:{on}"
        )
    size = geo["size"]
    for line, x, y, _ in geo["lines"]:
        if usual:  # the old expressions, so an unmoved card burns exactly as before
            y = f"h*{_FLAG_TOP:g}" + (f"+{flag_size[1]}+h*0.025" if flag_size else "")
        parts.append(
            f"drawtext=fontfile='{FONT_PATH}':text='{escape_ffmpeg_text(line)}'"
            f":fontsize='min(w,h)*{size}':fontcolor=white"
            + _backing(size, frame, _TITLE_OUTLINE)
            + f":x='{x}':y='{y}':{on}"
        )
    return ",".join(parts)


def _low_right(frame: Tuple[int, int]) -> int:
    """The right edge of the low lines (place, site): left of every step of the
    platforms' button column, which they sit beside."""
    return reel_safe_zone.zone(*frame).corner_left


def _place_fit(lines: Tuple[str, ...], frame: Tuple[int, int]) -> float:
    area = reel_safe_zone.zone(*frame)
    room = _low_right(frame) - area.left - 2 * _margin(_PLACE_FONT_SIZE, frame, _PLACE_OUTLINE)[1]
    return min(_fit(line, _PLACE_FONT_SIZE, room, frame) for line in lines)


def place_split(place: str, frame: Tuple[int, int] = (1080, 1920)) -> Tuple[str, ...]:
    """``place`` on two lines split at the word that keeps them largest (after a comma
    when one is near as large: a site, its county); one word: one line."""
    place = " ".join(place.split())
    words = place.split(" ")
    if len(words) < 2:
        return (place,)
    splits = [(" ".join(words[:cut]), " ".join(words[cut:])) for cut in range(1, len(words))]
    # A comma break reads as two names (a site, its county): preferred at a near size.
    return max(splits, key=lambda s: _place_fit(s, frame) + (0.002 if s[0].endswith(",") else 0))


def place_lines(place: str, frame: Tuple[int, int] = (1080, 1920)) -> Tuple[float, Tuple[str, ...]]:
    """``(size, lines)`` the place is drawn with: one line at up to
    :data:`_PLACE_FONT_SIZE` (share of ``min(w, h)``), or two split at a word
    (:func:`place_split`) when one line would be under :data:`_PLACE_ONE_LINE_MIN`.
    Raises ``ValueError`` when even two lines would
    be under ``reel_safe_zone.TEXT_MIN`` or measure under ``reel_safe_zone.LINE_MIN``:
    the reel is never burned unreadable, and a name is never cut (only split at a
    space). :func:`fit_place_label` picks what is shown instead."""
    place = " ".join(place.split())
    lines: Tuple[str, ...] = (place,)
    one = _place_fit(lines, frame)
    if one < _PLACE_ONE_LINE_MIN:
        two = place_split(place, frame)
        bonus = 0.002 if len(two) == 2 and two[0].endswith(",") else 0
        if len(two) == 2 and _place_fit(two, frame) + bonus > one:
            lines = two
    return _place_size(lines, frame), lines


def _place_size(lines: Tuple[str, ...], frame: Tuple[int, int]) -> float:
    """The size ``lines`` of a place are drawn at; ``ValueError`` when unreadable."""
    size = min(_place_fit(lines, frame), _PLACE_FONT_SIZE)
    if not _readable(size, frame):
        raise ValueError(
            f"place {' '.join(lines)!r} is too long to read on the reel, even on two lines "
            f"(lines at least {reel_safe_zone.min_line_px(*frame):.0f} px on {frame[0]}x{frame[1]})"
        )
    return size


def fit_place_label(
    place: str, county: str = "", frame: Tuple[int, int] = (1080, 1920)
) -> Tuple[str, str]:
    """``(label, note)``: what the place line shows on a ``frame`` and, when that is
    not ``place``, why. In order: ``place`` on one line or wrapped to two
    (:func:`place_lines`) at or above the readable floor; else the clip's
    ``county`` (the shorter label already verified against its GPS) the same way;
    else no place line at all. Never a smaller size, never a name cut short. The
    note goes on the outcome line and the render receipt, never silently."""
    place = " ".join((place or "").split())
    county = " ".join((county or "").split())
    if not place:
        return "", ""
    try:
        place_lines(place, frame)
        return place, ""
    except ValueError:
        pass
    floor = f"{reel_safe_zone.min_line_px(*frame):.0f} px"
    why = f"place {place!r} cannot fit the safe zone on two lines at the {floor} line floor"
    if county and county.casefold() != place.casefold():
        try:
            place_lines(county, frame)
            return county, f"{why}; the clip's county {county!r} shown"
        except ValueError:
            return "", f"{why}, nor can the county {county!r}; no place shown"
    return "", f"{why}; no place shown"


def place_font_size(place: str, frame: Tuple[int, int] = (1080, 1920)) -> float:
    """The place line's font size as a share of ``min(w, h)`` (:func:`place_lines`)."""
    return place_lines(place, frame)[0]


def safe_zone(width: int, height: int) -> Tuple[int, int, int, int]:
    """``(left, top, right, bottom)`` pixels burned text must stay inside
    (``reel_safe_zone.zone``; the low lines also keep left of its icon column)."""
    area = reel_safe_zone.zone(width, height)
    return area.left, area.top, area.right, area.bottom


def check_text_boxes(
    boxes: Mapping[str, Tuple[int, int, int, int]], frame: Tuple[int, int]
) -> None:
    """Raise ``ValueError`` (naming the element) when any ``(x, y, w, h)`` box
    crosses the safe zone (:func:`safe_zone` and Meta's bottom-right icon column).
    Run before anything is encoded."""
    left, top, right, bottom = safe_zone(*frame)
    area = reel_safe_zone.zone(*frame)
    for name, (x, y, w, h) in boxes.items():
        if not area.contains((x, y, x + w, y + h)):
            raise ValueError(
                f"{name} box x {x}..{x + w}, y {y}..{y + h} crosses the safe zone "
                f"x {left}..{right}, y {top}..{bottom} (and left of the button column: "
                + ", ".join(f"x {rx} below y {ry}" for rx, ry in area.rails)
                + ")"
            )


def _low_line(text_w: float, ink: int, frame: Tuple[int, int], align: str) -> Tuple[int, str]:
    """``(left edge, drawtext x)`` of a low line (place, site) ``text_w`` wide: ending at
    :func:`_low_right`, starting on the zone's left edge, or centred between them."""
    area = reel_safe_zone.zone(*frame)
    if align == "left":
        return area.left + ink, f"{area.left + ink}"
    if align == "centre":
        centre = (area.left + _low_right(frame)) // 2
        return math.floor(centre - text_w / 2), f"{centre}-text_w/2"
    right = _low_right(frame) - ink
    return math.floor(right - text_w), f"{right}-text_w"


def _site_xy(frame: Tuple[int, int], layout: Optional["TextLayout"] = None) -> Tuple[int, str, int]:
    """``(left edge, drawtext x, bottom)`` of the site's text box: its ink on the zone's
    bottom edge (raised by ``layout.stack_lift``), aligned as the stack is."""
    layout = layout or TextLayout()
    ink = _margin(_SITE_FONT_SIZE, frame, _SITE_OUTLINE)[1]
    width = _text_width(SITE_TEXT, min(frame) * _SITE_FONT_SIZE)
    left, x = _low_line(width, ink, frame, layout.stack_align)
    return left, x, reel_safe_zone.zone(*frame).bottom - ink - layout.stack_lift


def site_box(
    frame: Tuple[int, int] = (1080, 1920), lift: int = 0, layout: Optional["TextLayout"] = None
) -> Tuple[int, int, int, int]:
    """``(x, y, w, h)`` the site line covers (box, outline, shadow): on the zone's
    bottom edge (``lift`` pixels above it), left of the icon column (where ``layout``
    puts the stack)."""
    left, _, bottom = _site_xy(frame, _lay(layout, lift))
    px = min(frame) * _SITE_FONT_SIZE
    width = _text_width(SITE_TEXT, px)
    return _ink_box(left, bottom - _text_height(px), width, _SITE_FONT_SIZE, frame, _SITE_OUTLINE)


def _place_rows(place: str, frame: Tuple[int, int], layout: Optional["TextLayout"] = None) -> list:
    """``[(line, left, drawtext x, bottom, text_w)]`` of each place line's text box,
    top line first, stacked just above the site's box."""
    layout = layout or TextLayout()
    lines = layout.place_lines or place_lines(place, frame)[1]
    size = _place_size(lines, frame)
    px = min(frame) * size
    _, ink = _margin(size, frame, _PLACE_OUTLINE)
    pitch = _row_pitch(size, frame, _PLACE_OUTLINE)
    bottom = site_box(frame, layout=layout)[1] - round(frame[1] * _STACK_GAP_PX) - ink
    rows = []
    for row, line in enumerate(reversed(lines)):
        text_w = _text_width(line, px)
        left, x = _low_line(text_w, ink, frame, layout.stack_align)
        rows.append((line, left, x, bottom - row * pitch, text_w))
    return list(reversed(rows))


def place_box(
    place: str,
    frame: Tuple[int, int] = (1080, 1920),
    lift: int = 0,
    layout: Optional["TextLayout"] = None,
) -> Tuple[int, int, int, int]:
    """``(x, y, w, h)`` the place lines cover together: just above the site's box."""
    layout = _lay(layout, lift)
    size = _place_size(layout.place_lines or place_lines(place, frame)[1], frame)
    px = min(frame) * size
    return _union(
        [
            _ink_box(left, bottom - _text_height(px), w, size, frame, _PLACE_OUTLINE)
            for _, left, _, bottom, w in _place_rows(place, frame, layout)
        ]
    )


def place_filter(
    place: str,
    frame: Tuple[int, int] = (1080, 1920),
    lift: int = 0,
    layout: Optional["TextLayout"] = None,
    enable: str = "",
) -> str:
    """The drawtext filter(s) that burn the request's ``place`` for the whole reel
    (``enable``: a ``:enable='...'`` suffix that limits it to those seconds):
    one line (two for a long name, :func:`place_lines`) stacked above the site, on
    the quote's black backing box, aligned with the site's."""
    layout = _lay(layout, lift)
    size = _place_size(layout.place_lines or place_lines(place, frame)[1], frame)
    return ",".join(
        f"drawtext=fontfile='{FONT_PATH}':text='{escape_ffmpeg_text(line)}'"
        f":fontsize='min(w,h)*{size}':fontcolor=white"
        + _backing(size, frame, _PLACE_OUTLINE)
        + f":x='{x}':y='{bottom}-text_h'{enable}"
        for line, _, x, bottom, _ in _place_rows(place, frame, layout)
    )


def _stack_rows(place: str, frame: Tuple[int, int], layout: "TextLayout") -> Tuple[int, int]:
    """``(top, bottom)`` pixels of the place-over-site stack (no place: a one-line one,
    so the quote keeps its usual room). A stack that moves between segments
    (``layout.stack_segments``) gives the rows its segments on screen during
    ``layout.stack_window`` span together (all of them with no window)."""
    segments = [(0.0, None, layout)]
    if layout.stack_segments:
        segments = list(layout.stack_segments)
        if layout.stack_window is not None:
            w0, w1 = layout.stack_window
            shown = [g for g in segments if g[0] < w1 and (g[1] is None or g[1] > w0)]
            segments = shown or segments
    tops, bottoms = [], []
    for _, _, seg in segments:
        site = site_box(frame, layout=seg)
        top = place_box(place or "x", frame, layout=seg)[1]
        tops.append(min(top, site[1]))
        bottoms.append(site[1] + site[3])
    return min(tops), max(bottoms)


def text_boxes(
    frame: Tuple[int, int],
    title: str = "",
    place: str = "",
    quote: str = "",
    quote_top: Optional[int] = None,
    flag: Optional[Tuple[int, int]] = None,
    lift: int = 0,
    title_top: Optional[int] = None,
    layout: Optional["TextLayout"] = None,
) -> dict:
    """Every burned element's ``(x, y, w, h)`` box on a ``frame`` (``flag`` is the
    flag's drawn ``(w, h)``; ``lift`` raises the place and site stack, ``title_top``
    moves the title card) where ``layout`` puts them: the one place the layout is
    computed and checked."""
    layout = _lay(layout, lift, title_top=title_top, quote_top=quote_top)
    width, height = frame
    boxes = {"site": site_box(frame, layout=layout)}
    if place:
        boxes["place"] = place_box(place, frame, layout=layout)
    if title:
        boxes.update(_title_boxes(title, frame, flag, layout))
    if quote:
        lines = len(quote_lines(quote, layout.quote_width))
        w, h, x, y = quote_region(
            width, height, lines, layout.quote_top, layout.quote_width, layout.quote_align
        )
        boxes["quote"] = _union([(x, y, w, h), *_quote_line_boxes(quote, frame, layout)])
    return boxes


def _quote_line_chars(max_width: float = _QUOTE_MAX_WIDTH) -> int:
    """Most characters a quote line may hold at the minimum size."""
    return int(max_width / (_QUOTE_MIN_FONT_SIZE * _PLACE_EM_WIDTH))


def quote_lines(quote: str, max_width: float = _QUOTE_MAX_WIDTH) -> Tuple[str, ...]:
    """``quote`` wrapped into as few, evenly filled lines as keep every line
    within ``max_width`` of the frame at the minimum size. Raises ``ValueError``
    (quote refused) when a word is wider than a line or it needs more than
    :data:`_QUOTE_MAX_LINES` lines: it is never shrunk to fit."""
    words = quote.split()
    limit = _quote_line_chars(max_width)
    if any(len(word) > limit for word in words):
        raise ValueError(f"quote has a word too long to fit a line ({limit} characters)")

    def wrap(width: int) -> list:
        lines: list = []
        for word in words:
            if lines and len(lines[-1]) + 1 + len(word) <= width:
                lines[-1] += " " + word
            else:
                lines.append(word)
        return lines

    # The narrowest width that still needs only the fewest lines: balanced lines.
    fewest = len(wrap(limit))
    width = next(w for w in range(1, limit + 1) if len(wrap(w)) <= fewest)
    if fewest > _QUOTE_MAX_LINES:
        raise ValueError(
            f"quote needs {fewest} lines at the minimum size; at most {_QUOTE_MAX_LINES}"
        )
    return tuple(wrap(width))


def quote_font_size(quote: str) -> float:
    """The quote's font size as a share of ``min(w, h)``: always
    :data:`_QUOTE_MIN_FONT_SIZE`. Refuses (``ValueError``) a quote that cannot
    fit its lines at that size, never draws it smaller."""
    quote_lines(quote)
    return _QUOTE_MIN_FONT_SIZE


def quote_style_px(width: int, height: int) -> dict:
    """The quote's outline, shadow and box padding in pixels for a frame this
    size (drawtext takes these as integers, not expressions)."""
    size = min(width, height) * _QUOTE_MIN_FONT_SIZE
    return {
        "border": max(2, round(size * 0.07)),
        "shadow": max(2, round(size * 0.05)),
        "pad": round(size * 0.2),
    }


def _linear(code: float) -> float:
    return code / 12.92 if code <= 0.04045 else ((code + 0.055) / 1.055) ** 2.4


def text_contrast(background: float, opacity: float) -> float:
    """WCAG contrast of white text over a ``background`` (luma, 0-1) darkened by
    a black scrim at ``opacity`` (composited on the video's own luma values)."""
    return 1.05 / (_linear(background * (1 - opacity)) + 0.05)


def scrim_opacity(
    background: float,
    floor: float = _QUOTE_SCRIM_FLOOR,
    cap: float = _QUOTE_SCRIM_CAP,
    minimum: float = _QUOTE_MIN_CONTRAST,
) -> float:
    """The smallest scrim opacity (0.01 steps) from ``floor`` up that gives white
    text ``minimum`` contrast over ``background``. Raises ``ValueError`` when
    even ``cap`` cannot: the reel is never rendered unreadable."""
    for percent in range(round(floor * 100), round(cap * 100) + 1):
        if text_contrast(background, percent / 100) >= minimum:
            return percent / 100
    raise ValueError(
        f"quote unreadable: contrast {text_contrast(background, cap):.2f}:1 at the "
        f"{cap:g} scrim cap, need {minimum:g}:1 (background luma {background:.2f})"
    )


def quote_region(
    width: int,
    height: int,
    lines: int,
    top: Optional[int] = None,
    max_width: float = _QUOTE_MAX_WIDTH,
    align: str = "centre",
) -> Tuple[int, int, int, int]:
    """``(w, h, x, y)`` in pixels of the box the quote's lines and scrim cover,
    its top edge at ``top`` (default: where the title card's flag sat), lines up to
    ``max_width`` of the frame wide, centred or on the zone's left or right edge."""
    px = quote_style_px(width, height)
    pad = px["pad"]
    size = min(width, height) * _QUOTE_MIN_FONT_SIZE
    region_w = min(width, round(width * max_width + 2 * pad))
    region_h = min(height, round(size * _QUOTE_LINE_PITCH * lines + 2 * pad))
    if top is None:
        top = round(height * _FLAG_TOP - pad)
    top = max(0, top)
    area = reel_safe_zone.zone(width, height)
    if align == "left":
        x = area.left + px["border"]
    elif align == "right":  # left of the button column at the box's own height
        right = area.right_at(top + region_h + px["border"] + px["shadow"])
        x = right - px["border"] - px["shadow"] - region_w
    else:
        x = (width - region_w) // 2
    return region_w, min(region_h, height - top), x, top


def _quote_rows(quote: str, frame: Tuple[int, int], layout: "TextLayout") -> list:
    """``[(line, left, drawtext x, y, text_w)]`` of each quote line on ``layout``."""
    width, height = frame
    lines = quote_lines(quote, layout.quote_width)
    size = _QUOTE_MIN_FONT_SIZE
    px = quote_style_px(width, height)
    rw, _, rx, ry = quote_region(
        width, height, len(lines), layout.quote_top, layout.quote_width, layout.quote_align
    )
    first = ry + px["pad"]
    rows = []
    for i, line in enumerate(lines):
        text_w = _text_width(line, min(frame) * size)
        y = str(first) + (f"+min(w,h)*{size * _QUOTE_LINE_PITCH * i:.4f}" if i else "")
        y_px = first + min(frame) * size * _QUOTE_LINE_PITCH * i
        if layout.quote_align == "left":
            left, x = rx + px["pad"], f"{rx + px['pad']}"
        elif layout.quote_align == "right":
            right = rx + rw - px["pad"]
            left, x = math.floor(right - text_w), f"{right}-text_w"
        else:
            left, x = math.floor((width - text_w) / 2), "(w-text_w)/2"
        rows.append((line, left, x, y, y_px, text_w))
    return rows


def _quote_line_boxes(quote: str, frame: Tuple[int, int], layout: "TextLayout") -> list:
    """Each quote line's ``(x, y, w, h)`` as the guard measures it (box, outline, shadow)."""
    px = quote_style_px(*frame)
    grow = px["border"] + px["pad"]
    h = _text_height(min(frame) * _QUOTE_MIN_FONT_SIZE)
    return [
        (
            math.floor(left - grow),
            math.floor(y_px - grow),
            math.ceil(w + 2 * grow + px["shadow"]),
            math.ceil(h + 2 * grow + px["shadow"]),
        )
        for _, left, _, _, y_px, w in _quote_rows(quote, frame, layout)
    ]


def _quote_spans(
    width: int, height: int, place: str = "x", layout: Optional["TextLayout"] = None
) -> list:
    """``[(top, bottom)]`` pixel bands the quote's box may sit in: below the platforms'
    top bars, above the bottom band and any step of the button column its width
    reaches (a right-aligned quote moves left of it instead), and above or below the
    place-over-site stack where ``layout`` puts it (its outline and shadow inside too)."""
    layout = layout or TextLayout()
    frame = (width, height)
    px = quote_style_px(width, height)
    area = reel_safe_zone.zone(width, height)
    gap = round(height * _STACK_GAP_PX)
    stack_top, stack_bottom = _stack_rows(place, frame, layout)
    floor = area.bottom
    if layout.quote_align != "right":
        w, _, x, _ = quote_region(width, height, 1, 0, layout.quote_width, layout.quote_align)
        floor = area.floor_at(x + w + px["border"] + px["shadow"])
    lowest = min(stack_top - gap, floor)
    spans = [(area.top + px["border"], int(lowest) - px["border"] - px["shadow"])]
    below = (stack_bottom + gap + px["border"], floor - px["border"] - px["shadow"])
    if below[1] > below[0]:
        spans.append(below)
    return spans


def _quote_safe_zone(width: int, height: int, place: str = "x", lift: int = 0) -> Tuple[int, int]:
    """``(top, bottom)`` in pixels the quote's box must stay inside: below the
    platforms' top bars, above the place line and the site (which sit above the
    caption band and the progress bar, raised ``lift`` pixels off the subject)."""
    return _quote_spans(width, height, place, _lay(None, lift))[0]


def quote_candidate_tops(
    width: int,
    height: int,
    lines: int,
    place: str = "x",
    lift: int = 0,
    layout: Optional["TextLayout"] = None,
) -> Tuple[int, ...]:
    """Every box top (pixels) a quote of ``lines`` lines may take inside the safe zone,
    clear of the place and site stack (raised ``lift``, or where ``layout`` puts it)."""
    block = quote_region(width, height, lines, 0)[1]
    step = max(1, round(height * _QUOTE_TOP_STEP))
    tops: list = []
    for low, high in _quote_spans(width, height, place, _lay(layout, lift)):
        tops.extend(range(low, high - block + 1, step))
    return tuple(tops)


def choose_quote_top(
    scores: Mapping[int, float],
    block_height: int,
    frame: Tuple[int, int],
    limit: float = _QUOTE_MAX_DETAIL,
    place: str = "x",
    lift: int = 0,
    avoid: Iterable[Tuple[int, int, int, int]] = (),
    layout: Optional["TextLayout"] = None,
) -> int:
    """The box top (pixels) with the least scene detail. ``scores`` maps a
    candidate top to its detail score; a candidate outside the platform safe
    zone for a ``block_height`` box in ``frame`` is ignored. Scores are compared
    to whole numbers and a tie goes to the higher band (sky first). Raises
    ``ValueError`` when no candidate is at or under ``limit``: the quote would
    cover the scene, so it is never placed. A band whose box meets a subject box in
    ``avoid`` (``(x0, y0, x1, y1)`` pixels, :func:`find_subjects`) is never taken."""
    layout = _lay(layout, lift)
    spans = _quote_spans(*frame, place, layout)
    usable = {
        t: round(v)
        for t, v in scores.items()
        if any(low <= t and t + block_height <= high for low, high in spans)
    }
    if not usable:
        raise ValueError("quote would cover the scene: no band inside the safe zone was scored")
    avoid = tuple(avoid)
    if avoid:
        w, _, x, _ = quote_region(*frame, 1, 0, layout.quote_width, layout.quote_align)
        usable = {t: v for t, v in usable.items() if _clear((x, t, w, block_height), avoid)}
        if not usable:
            raise ValueError("quote would cover the subject: every band meets a person or animal")
    top = min(usable, key=lambda t: (usable[t], t))
    if usable[top] > limit:
        raise ValueError(
            f"quote would cover the scene: the quietest band has detail {usable[top]}, "
            f"over the limit of {limit:g}"
        )
    return top


def _run_ffmpeg_raw(source: Path, start: float, duration: float, vf: str, what: str) -> bytes:
    cmd = ["ffmpeg", "-nostats", "-loglevel", "error", "-ss", f"{start:g}", "-t", f"{duration:g}"]
    cmd += ["-i", str(source), "-an", "-vf", vf, "-f", "rawvideo", "-"]
    proc = subprocess.run(cmd, capture_output=True)  # noqa: S603 - fixed argv
    if proc.returncode != 0 or not proc.stdout:
        err = proc.stderr.decode("utf-8", "replace")[-400:]
        raise RuntimeError(f"could not measure the {what} (rc={proc.returncode}): {err}")
    return proc.stdout


def measure_quote_detail(
    source: Path,
    width: int,
    height: int,
    lines: int,
    start: float,
    duration: float,
    place: str = "x",
    lift: int = 0,
    layout: Optional["TextLayout"] = None,
) -> dict:
    """Scene detail under each candidate box top (see :func:`quote_candidate_tops`)
    over the quote's time window: frames sampled at :data:`_QUOTE_LUMA_FPS`, edges
    found with Sobel, a row's detail is its mean edge strength across the box
    width (``layout``'s quote width and alignment), a box's is its busiest row (so a
    thin horizon or ridge counts in full), and the worst sampled frame is kept.
    Raises ``RuntimeError``."""
    layout = _lay(layout, lift)
    rows = _QUOTE_SCAN_ROWS
    rw, _, rx, _ = quote_region(width, height, lines, 0, layout.quote_width, layout.quote_align)
    usual = quote_region(width, height, lines, 0)[0]
    cols = max(8, round(_QUOTE_SCAN_COLS * rw / usual))  # the same scale for every width
    vf = (
        f"fps={_QUOTE_LUMA_FPS},crop={rw}:{height}:{rx}:0,scale={cols}:{rows}:flags=area,"
        "format=gray,sobel=planes=1"
    )
    raw = _run_ffmpeg_raw(source, start, duration, vf, "quote background detail")
    frame_bytes = cols * rows
    block = quote_region(width, height, lines, 0)[1]
    tops = quote_candidate_tops(width, height, lines, place, layout=layout)
    worst: dict = {}
    for offset in range(0, len(raw) - frame_bytes + 1, frame_bytes):
        frame = raw[offset : offset + frame_bytes]
        row = [sum(frame[r * cols : (r + 1) * cols]) / cols for r in range(rows)]
        for top in tops:
            first = top * rows // height
            last = min(rows, -(-(top + block) * rows // height))
            worst[top] = max(worst.get(top, 0.0), max(row[first:last]))
    return worst


def measure_quote_luma(
    source: Path,
    width: int,
    height: int,
    lines: int,
    start: float,
    duration: float,
    top: Optional[int] = None,
    layout: Optional["TextLayout"] = None,
) -> float:
    """Luma (0-1) at the :data:`_QUOTE_LUMA_PERCENTILE`th percentile of the
    quote's screen region (its box at ``top``, ``layout``'s width and alignment) over
    its time window, from frames sampled at :data:`_QUOTE_LUMA_FPS`. Raises
    ``RuntimeError`` when it cannot be read."""
    layout = layout or TextLayout()
    rw, rh, rx, ry = quote_region(width, height, lines, top, layout.quote_width, layout.quote_align)
    vf = (
        f"fps={_QUOTE_LUMA_FPS},crop={rw}:{rh}:{rx}:{ry},"
        "scale=96:-2:in_range=auto:out_range=full,format=gray"
    )
    values = sorted(_run_ffmpeg_raw(source, start, duration, vf, "quote background"))
    index = min(len(values) - 1, math.ceil(len(values) * _QUOTE_LUMA_PERCENTILE / 100) - 1)
    return values[index] / 255


def _frame_size(source: Path) -> Tuple[int, int]:
    """``(width, height)`` of ``source`` as ffmpeg's filters see it: a phone
    clip's rotation tag is applied (ffmpeg autorotates), so its sides swap."""
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-of", "json"]
    cmd += ["-show_entries", "stream=width,height:stream_side_data=rotation", str(source)]
    proc = subprocess.run(cmd, capture_output=True, text=True)  # noqa: S603 - fixed argv
    try:
        stream = json.loads(proc.stdout)["streams"][0]
        w, h = int(stream["width"]), int(stream["height"])
        rotation = next(
            (int(d["rotation"]) for d in stream.get("side_data_list", []) if "rotation" in d), 0
        )
    except (ValueError, KeyError, IndexError):
        raise RuntimeError(
            f"could not read the frame size of {source}: {proc.stderr[-300:]}"
        ) from None
    return (h, w) if rotation % 180 == 90 else (w, h)


def quote_window(
    after: float = TITLE_CARD_SECONDS, at: Optional[float] = None
) -> Tuple[float, float]:
    """``(start, end)`` seconds the quote is shown: from ``at`` when given (the start
    :func:`reel_sights.quote_start_for` chose over the quote's shot), else
    :data:`QUOTE_GAP_SECONDS` ``after`` the title card."""
    start = float(at) if at is not None else after + QUOTE_GAP_SECONDS
    return start, start + QUOTE_SECONDS


def quote_filter(
    quote: str,
    after: float = TITLE_CARD_SECONDS,
    width: int = 1080,
    height: int = 1920,
    opacity: float = _QUOTE_SCRIM_FLOOR,
    top: Optional[int] = None,
    layout: Optional["TextLayout"] = None,
    at: Optional[float] = None,
) -> str:
    """Drawtext filters that fade ``quote`` in (from ``at`` when given, else) :data:`QUOTE_GAP_SECONDS` after
    ``after`` (the title card's end; 0 with no card), hold it, and fade it out
    :data:`QUOTE_SECONDS` later. Centred (or where ``layout`` aligns it), its box
    starting ``top`` pixels down (:func:`choose_quote_top`; default where the title
    card's flag sat). Each line sits on a black box at ``opacity`` that fades with
    it; outline, shadow and box padding are in pixels for a ``width`` x ``height``
    frame."""
    layout = layout or TextLayout(quote_top=top)
    start, end = quote_window(after, at)
    fade = _QUOTE_FADE_SECONDS
    alpha = (
        f"if(lt(t,{start + fade:g}),(t-{start:g})/{fade:g},"
        f"if(gt(t,{end - fade:g}),({end:g}-t)/{fade:g},1))"
    )
    size = _QUOTE_MIN_FONT_SIZE
    px = quote_style_px(width, height)
    parts = []
    for line, _, x, y, _, _ in _quote_rows(quote, (width, height), layout):
        parts.append(
            f"drawtext=fontfile='{FONT_PATH}':text='{escape_ffmpeg_text(line)}'"
            f":fontsize='min(w,h)*{size}':fontcolor=white"
            f":borderw={px['border']}:bordercolor=black@0.7"
            f":shadowcolor=black@0.5:shadowx={px['shadow']}:shadowy={px['shadow']}"
            f":box=1:boxcolor=black@{opacity:g}:boxborderw={px['pad']}"
            f":x='{x}':y='{y}'"
            f":alpha='{alpha}':enable='between(t,{start:g},{end:g})'"
        )
    return ",".join(parts)


def _stack_enable(start: float, end: Optional[float]) -> str:
    """The ``:enable`` suffix that shows a stack segment from ``start`` to ``end`` (the
    reel's end when ``None``): :func:`_window` reads it back for the subject gate."""
    if end is None:
        return f":enable='gte(t,{start:g})'"
    return f":enable='between(t,{start:g},{end:g})'"


def _site_filter(frame: Tuple[int, int], layout: "TextLayout", enable: str = "") -> str:
    """The drawtext filter that burns :data:`SITE_TEXT` where ``layout`` puts the stack."""
    _, x, bottom = _site_xy(frame, layout)
    return (
        f"drawtext=fontfile='{FONT_PATH}':text='{escape_ffmpeg_text(SITE_TEXT)}'"
        f":fontsize='min(w,h)*{_SITE_FONT_SIZE}':fontcolor=white"
        + _backing(_SITE_FONT_SIZE, frame, _SITE_OUTLINE)
        + f":x='{x}':y='{bottom}-text_h'{enable}"
    )


def site_text_filter(
    title: str = "",
    place: str = "",
    flag: Optional[Path] = None,
    quote: str = "",
    quote_opacity: float = _QUOTE_SCRIM_FLOOR,
    frame: Tuple[int, int] = (1080, 1920),
    quote_top: Optional[int] = None,
    lift: int = 0,
    title_top: Optional[int] = None,
    layout: Optional["TextLayout"] = None,
    quote_at: Optional[float] = None,
) -> str:
    """The drawtext filter that burns :data:`SITE_TEXT` for the whole reel:
    semi-transparent white with a dark edge, so it reads on sky and on grass.
    With a ``title``, the opening title card (:func:`title_card_filter`, with
    ``flag`` over it when given) first;
    with a ``quote``, its lines (:func:`quote_filter`) after the card; with a
    ``place``, its line (:func:`place_filter`) before the site. Each where
    ``layout`` (:func:`plan_text_layout`) puts it; with none, in its usual place."""
    layout = _lay(layout, lift, title_top=title_top, quote_top=quote_top)
    flag_size = None
    if flag is not None:
        from PIL import Image

        with Image.open(flag) as image:
            flag_w = max(2, round(frame[0] * _FLAG_W / 2) * 2)
            flag_size = (flag_w, max(2, round(flag_w * image.height / image.width)))
    check_text_boxes(text_boxes(frame, title, place, quote, None, flag_size, layout=layout), frame)
    for _, _, seg in layout.stack_segments:  # each position the stack moves to
        check_text_boxes(text_boxes(frame, "", place, layout=seg), frame)
    parts = [title_card_filter(title, flag, frame, layout=layout)] if title else []
    if quote:
        after = TITLE_CARD_SECONDS if title else 0
        parts.append(
            quote_filter(
                quote, after, frame[0], frame[1], quote_opacity, layout=layout, at=quote_at
            )
        )
    stacks = []
    for start, end, seg in layout.stack_segments or ((0.0, None, layout),):
        on = _stack_enable(start, end) if layout.stack_segments else ""
        if place:
            stacks.append(place_filter(place, frame, layout=seg, enable=on))
        stacks.append(_site_filter(frame, seg, on))
    return ",".join([*parts, *stacks])


# --- keeping text off the subject --------------------------------------------------------


Subject = Tuple[float, Tuple[int, int, int, int]]


def _subject_model() -> Optional[Path]:
    """The COCO model the privacy blur reads people with (``drive.person_model_*``)."""
    from ..analysis import resolve_person_model
    from ..config import get_config

    return resolve_person_model(get_config().drive)


def find_subjects(source: Path, frame: Tuple[int, int], detector=None) -> Tuple[Subject, ...]:
    """Every person or animal (:data:`_SUBJECT_CLASSES`) in ``source``: ``(t, (x0, y0,
    x1, y1))`` with ``t`` the sample's second and the box in ``frame`` pixels, grown by
    :data:`_SUBJECT_MARGIN`. Frames are read :data:`_SUBJECT_SCAN_W` wide at
    :data:`_SUBJECT_FPS`. Raises ``RuntimeError`` when the model does not resolve or
    the clip cannot be read: text is never placed on a guess."""
    if detector is None:
        model = _subject_model()
        if model is None:
            raise RuntimeError(
                "the reel's subject cannot be found: the COCO model did not resolve "
                "(drive.person_model_*), so no text can be placed clear of it"
            )
        from redactcam.detect import YoloDetector

        detector = YoloDetector(
            model, _SUBJECT_INFER, _SUBJECT_IOU, 0.0, class_filter=_SUBJECT_CLASSES
        )
    import numpy as np

    width, height = frame
    scan_w = _SUBJECT_SCAN_W
    scan_h = round(scan_w * height / width / 2) * 2
    vf = f"fps={_SUBJECT_FPS},scale={scan_w}:{scan_h},format=bgr24"
    raw = _run_ffmpeg_raw(source, 0, 1e5, vf, "reel's subject")
    size = scan_w * scan_h * 3
    kx, ky = width / scan_w, height / scan_h
    pad = round(min(frame) * _SUBJECT_MARGIN)
    found = []
    for i in range(len(raw) // size):
        image = np.frombuffer(raw[i * size : (i + 1) * size], np.uint8).reshape(scan_h, scan_w, 3)
        for x, y, w, h in detector.detect(image, _SUBJECT_CONF):
            box = (
                max(0, round(x * kx) - pad),
                max(0, round(y * ky) - pad),
                min(width, round((x + w) * kx) + pad),
                min(height, round((y + h) * ky) + pad),
            )
            found.append((i / _SUBJECT_FPS, box))
    return tuple(found)


def _clear(box: Tuple[int, int, int, int], others: Iterable[Tuple[int, int, int, int]]) -> bool:
    """Whether an ``(x, y, w, h)`` box meets none of ``others`` (``(x0, y0, x1, y1)``)."""
    x, y, w, h = box
    return all(not (x < x1 and x0 < x + w and y < y1 and y0 < y + h) for x0, y0, x1, y1 in others)


def subjects_between(subjects: Iterable[Subject], start: float, end: float) -> tuple:
    """The boxes of ``subjects`` on screen at any moment of ``[start, end)``."""
    span = 1 / _SUBJECT_FPS
    return tuple(box for t, box in subjects if t < end and t + span > start)


def choose_stack_lift(frame: Tuple[int, int], place: str, subjects: Iterable[Subject]) -> int:
    """How many pixels the place and site stack rises from the zone's bottom so it
    meets no subject box at any moment: the least that clears them all (0 when the
    clip has none in the way). Raises ``ValueError`` when no height inside the safe
    zone is clear."""
    boxes = subjects_between(subjects, 0, math.inf)
    area = reel_safe_zone.zone(*frame)
    step = max(1, round(frame[1] * _QUOTE_TOP_STEP))
    for lift in range(0, area.bottom - area.top, step):
        stack = [site_box(frame, lift)] + ([place_box(place, frame, lift)] if place else [])
        if not all(area.contains((x, y, x + w, y + h)) for x, y, w, h in stack):
            break
        if all(_clear(b, boxes) for b in stack):
            return lift
    raise ValueError("place and site would cover the subject: no clear height in the safe zone")


def choose_title_top(
    frame: Tuple[int, int],
    title: str,
    flag: Optional[Tuple[int, int]],
    subjects: Iterable[Subject],
    lift: int = 0,
    place: str = "",
) -> Optional[int]:
    """The title card's top (pixels): ``None`` (its usual place) when that meets no
    subject box while the card shows and no part of the place and site stack;
    otherwise the clear top nearest it, the higher on a tie. Raises ``ValueError``
    when no top inside the safe zone is clear."""
    avoid = list(subjects_between(subjects, 0, TITLE_CARD_SECONDS))
    for x, y, w, h in [site_box(frame, lift)] + ([place_box(place, frame, lift)] if place else []):
        gap = round(frame[1] * _STACK_GAP_PX)
        avoid.append((x, y - gap, x + w, y + h))
    area = reel_safe_zone.zone(*frame)

    def fits(top: int) -> bool:
        boxes = text_boxes(frame, title, flag=flag, title_top=top)
        card = [boxes[k] for k in ("flag", "title") if k in boxes]
        return all(area.contains((x, y, x + w, y + h)) and _clear((x, y, w, h), avoid)
                   for x, y, w, h in card)  # fmt: skip

    usual = round(frame[1] * _FLAG_TOP)
    if fits(usual):
        return None
    step = max(1, round(frame[1] * _QUOTE_TOP_STEP))
    tops = [t for t in range(area.top, area.bottom, step) if fits(t)]
    if not tops:
        raise ValueError("title card would cover the subject: no clear top in the safe zone")
    return min(tops, key=lambda t: (abs(t - usual), t))


class SubjectCoveredError(RuntimeError):
    """Burned text would touch the clip's subject: the reel is refused, never posted.
    ``layout`` is the render receipt's ``text_layout`` record, saying why."""

    def __init__(self, message: str, layout: Optional[dict] = None) -> None:
        super().__init__(message)
        self.layout = layout or {}


def _as_xyxy(rect) -> Tuple[int, int, int, int]:
    from .. import reel_subject

    return reel_subject.as_box(rect)


def _subject_hull(samples, start: float, end: Optional[float]):
    """:func:`reel_subject.hull` with one detector sampling step either side."""
    from .. import reel_subject

    return reel_subject.hull(samples, start, end, 1 / _SUBJECT_FPS)


def _cost(rect, subject) -> int:
    """Pixels of ``rect`` (``(x, y, w, h)``, grown a pixel so edge contact counts) on
    the ``subject`` box."""
    from .. import reel_subject

    x0, y0, x1, y1 = _as_xyxy(rect)
    return reel_subject.overlap((x0 - 1, y0 - 1, x1 + 1, y1 + 1), subject)


def _inside(rects, frame: Tuple[int, int]) -> bool:
    area = reel_safe_zone.zone(*frame)
    return all(area.contains((x, y, x + w, y + h)) for x, y, w, h in rects)


def _rows_clear(rects, rows: Tuple[int, int], gap: int) -> bool:
    """True when no ``rect`` shares a pixel row with ``rows`` (``gap`` either side)."""
    return all(y + h <= rows[0] - gap or y >= rows[1] + gap for _, y, _, h in rects)


def _choose(candidates, subject) -> Tuple[Any, int]:
    """``(layout, cost)`` of the candidate (``(rank, layout, rects)``) with the least
    subject under it, then the lowest rank (its usual place first)."""
    best = min(candidates, key=lambda c: (sum(_cost(r, subject) for r in c[2]), c[0]))
    return best[1], sum(_cost(r, subject) for r in best[2])


def _tops(frame: Tuple[int, int], usual: int) -> list:
    """Block tops to try: down the safe zone in :data:`_QUOTE_TOP_STEP` steps, and ``usual``."""
    area = reel_safe_zone.zone(*frame)
    step = max(1, round(frame[1] * _QUOTE_TOP_STEP))
    return sorted({usual, *range(area.top, area.bottom, step)})


def _near(moved: int, frame: Tuple[int, int]) -> int:
    return abs(moved) // max(1, round(frame[1] * _BAND_NEAR))


def _stack_candidates(place: str, frame: Tuple[int, int]) -> list:
    """Every ``(rank, layout, rects)`` the place-over-site stack may take: each
    alignment, wrap and lift inside the safe zone, at its usual readable size."""
    variants = [()]
    if place:
        usual = place_lines(place, frame)[1]
        split = place_split(place, frame)
        if len(usual) == 1 and len(split) == 2:
            try:
                _place_size(split, frame)
                variants.append(split)
            except ValueError:
                pass
    candidates = []
    area = reel_safe_zone.zone(*frame)
    for wrap, lines in enumerate(variants):
        for a, align in enumerate(_STACK_ALIGNS):
            base = TextLayout(stack_align=align, place_lines=lines)
            rects = [site_box(frame, layout=base)] + (
                [place_box(place, frame, layout=base)] if place else []
            )
            for lift in range(0, area.bottom - area.top, max(1, round(frame[1] * _QUOTE_TOP_STEP))):
                moved = [(x, y - lift, w, h) for x, y, w, h in rects]
                if _inside(moved, frame):
                    layout = TextLayout(stack_lift=lift, stack_align=align, place_lines=lines)
                    candidates.append(((_near(lift, frame), wrap, a, lift), layout, moved))
    return candidates


def _plan_stack(place: str, frame: Tuple[int, int], subject) -> Tuple["TextLayout", int]:
    """The place-over-site stack's lift, alignment and place lines with the least of
    the whole reel's ``subject`` under it (in its usual place when nothing is)."""
    return _choose(_stack_candidates(place, frame), subject)


def _stack_cuts(samples, cuts) -> list:
    """Seconds a moving stack may change position at, ascending: the caller's ``cuts``
    (the reel's shot boundaries) when given, else the moments the subject's samples
    start and stop being on screen (each sample's second, one step after it, two
    steps before it), so a cut lands in the gaps between subjects."""
    step = 1 / _SUBJECT_FPS
    if cuts:
        found = {float(c) for c in cuts}
    else:
        found = {
            t + k * step for t in {s.t for s in samples if s.box is not None} for k in (-2, 0, 1)
        }
    return sorted(round(c, 3) for c in found if c > 0)


def _plan_stack_segments(place: str, frame: Tuple[int, int], samples, cuts=()) -> list:
    """``[(start, end, layout, cost)]`` covering the reel from 0 to its end (``end``
    ``None``), the stack's position per segment. A single segment when one position
    clears the whole reel's subject (:func:`_plan_stack`, exactly as before). Otherwise
    each segment runs as far as one position clears its own subject (the hull of its
    samples with a sampling step either side), then the next begins: at the
    caller's ``cuts`` when given, else wherever the samples change. A segment no
    position clears keeps the least-subject one (its ``cost`` over 0), which the gate refuses."""
    candidates = _stack_candidates(place, frame)
    layout, cost = _choose(candidates, _subject_hull(samples, 0, None))
    if cost == 0:
        return [(0.0, None, layout, 0)]
    options = _stack_cuts(samples, cuts)
    segments = []
    start = 0.0
    while True:
        later = [c for c in options if c > start]
        rest, cost = _choose(candidates, _subject_hull(samples, start, None))
        if cost == 0 or not later:  # one position clears everything left (or no cut is left)
            segments.append((start, None, rest, cost))
            return segments
        best = None  # (end, layout) of the furthest cut one position clears
        for c in later:
            chosen, cost = _choose(candidates, _subject_hull(samples, start, c))
            if cost:
                break
            best = (c, chosen, 0)
        if best is None:  # not even the nearest cut clears: the least subject, then the gate
            chosen, cost = _choose(candidates, _subject_hull(samples, start, later[0]))
            best = (later[0], chosen, cost)
        segments.append((start, best[0], best[1], best[2]))
        start = best[0]


def _plan_title(title, frame, flag, stack: "TextLayout", place: str, subject):
    """The title card's top, alignment and lines with the least of its seconds'
    ``subject`` under it, clear of the stack's rows."""
    usual_top = round(frame[1] * _FLAG_TOP)
    gap = round(frame[1] * _STACK_GAP_PX)
    rows = _stack_rows(place, frame, stack)
    split = title_split(title)
    # Over the flag on one line, then on two; then beside the flag (one row high).
    variants = [((), False), (split, False)] if len(split) == 2 else [((), False)]
    if flag is not None:
        variants += [(lines, True) for lines, _ in variants]
    candidates = []
    for wrap, (lines, beside) in enumerate(variants):
        for a, align in enumerate(_TITLE_ALIGNS):
            shape = replace(stack, title_lines=lines, title_align=align, title_beside=beside)
            for top in _tops(frame, usual_top):
                try:  # laid out at each height: beside the button column it is narrower
                    boxes = _title_boxes(title, frame, flag, replace(shape, title_top=top))
                except ValueError:  # too small to read in that shape there
                    continue
                moved = list(boxes.values())
                if _inside(moved, frame) and _rows_clear(moved, rows, gap):
                    layout = replace(shape, title_top=top)
                    rank = (_near(top - usual_top, frame), wrap, a, abs(top - usual_top))
                    candidates.append((rank, layout, moved))
    if not candidates:
        raise ValueError(f"title card {title!r} has no room clear of the place and site")
    return _choose(candidates, subject)


def _plan_quote(quote, frame, base: "TextLayout", place: str, subject, detail) -> Tuple:
    """The quote's top, width and alignment: of the bands clear of its seconds'
    ``subject``, the quietest (:func:`choose_quote_top`) at the widest width and usual
    alignment that has one; with none clear, the least subject then the least detail.
    ``detail(layout)`` gives :func:`measure_quote_detail`'s scores for a layout.
    Raises ``ValueError`` when the bands clear of the subject are all too busy."""
    width, height = frame
    seen = []
    clear_but_busy = None
    for w, max_width in enumerate(_QUOTE_WIDTHS):
        try:
            lines = len(quote_lines(quote, max_width))
        except ValueError:
            continue
        block = quote_region(width, height, lines, 0)[1]
        for a, align in enumerate(_QUOTE_ALIGNS):
            layout = replace(base, quote_width=max_width, quote_align=align)
            scores = detail(layout)
            x, y0, bw, bh = text_boxes(frame, quote=quote, layout=replace(layout, quote_top=0))[
                "quote"
            ]
            costs = {}
            for top in scores:
                rect = (x, y0 + top, bw, bh)
                if _inside([rect], frame):
                    costs[top] = _cost(rect, subject)
                    seen.append(
                        (
                            (costs[top], round(scores[top]), w, a, top),
                            replace(layout, quote_top=top),
                        )
                    )
            clear = {t: v for t, v in scores.items() if costs.get(t) == 0}
            if not clear:
                continue
            try:
                top = choose_quote_top(clear, block, frame, place=place, layout=layout)
            except ValueError as exc:
                clear_but_busy = clear_but_busy or exc
                continue
            return replace(layout, quote_top=top), 0, scores[top]
    if clear_but_busy is not None:
        raise clear_but_busy
    if not seen:
        raise ValueError("quote would cover the scene: no band inside the safe zone was scored")
    (cost, score, *_), layout = min(seen, key=lambda s: s[0])
    return layout, cost, score


def _even_detail(quote: str, frame: Tuple[int, int], place: str) -> Callable:
    """Quote band scores with no footage to read: every band equally quiet."""

    def detail(layout: "TextLayout") -> dict:
        lines = len(quote_lines(quote, layout.quote_width))
        return dict.fromkeys(quote_candidate_tops(*frame, lines, place, layout=layout), 0.0)

    return detail


def plan_text_layout(
    frame: Tuple[int, int],
    samples,
    *,
    title: str = "",
    place: str = "",
    quote: str = "",
    flag: Optional[Tuple[int, int]] = None,
    detail: Optional[Callable[["TextLayout"], Mapping[int, float]]] = None,
    quote_at: Optional[float] = None,
    cuts: Sequence[float] = (),
) -> Tuple["TextLayout", dict]:
    """``(layout, record)``: where each line goes so it misses the clip's subject.

    ``samples`` are ``reel_subject.Sample``s, one per box :func:`find_subjects` saw. Each is
    checked against the :func:`reel_subject.hull` of the subject over the seconds it
    is on screen: the place-over-site stack the whole reel, the title card its
    :data:`TITLE_CARD_SECONDS`, the quote its :func:`quote_window`. The stack goes
    first (it is up the longest), then the title and the quote in the rows it leaves.
    Each tries its usual place first, then other alignments, wrapped lines (a title on
    two lines, a place on two, a quote narrower) and other heights inside the
    platforms' safe zone, all at its usual readable size, and takes one the subject
    is clear of; with none, the one with the least subject under it, which the burn's
    gate (:func:`_check_subject_clear`) then refuses. ``record`` (the receipt's
    ``text_layout``) gives each window's subject box, each element's chosen box and
    the subject pixels under it. ``detail(layout)`` scores the quote's bands
    (:func:`measure_quote_detail`); ``ValueError`` when no quiet band is clear."""

    whole = _subject_hull(samples, 0, None)
    record: dict = {
        "scan_fps": _SUBJECT_FPS,
        "boxes_seen": len(samples),
        "subject": {"whole_reel": list(whole) if whole else None},
        "bands": {},
    }
    segments = _plan_stack_segments(place, frame, samples, cuts)
    layout, cost = segments[0][2], sum(seg[3] for seg in segments)
    if len(segments) > 1:  # no one position clears the reel: the stack moves between shots
        layout = replace(
            layout,
            stack_segments=tuple((start, end, seg) for start, end, seg, _ in segments),
        )
    record["bands"]["site"] = {
        "box": list(site_box(frame, layout=segments[0][2])),
        "align": layout.stack_align,
    }
    if place:
        record["bands"]["place"] = {
            "box": list(place_box(place, frame, layout=segments[0][2])),
            "lines": len(layout.place_lines or place_lines(place, frame)[1]),
            "align": layout.stack_align,
        }
    record["bands"]["stack_subject_px"] = cost
    if len(segments) > 1:
        record["bands"]["stack_segments"] = [
            {
                "start": start,
                "end": end,
                "subject": list(_subject_hull(samples, start, end) or ()) or None,
                "site": {"box": list(site_box(frame, layout=seg)), "align": seg.stack_align},
                **(
                    {
                        "place": {
                            "box": list(place_box(place, frame, layout=seg)),
                            "lines": len(seg.place_lines or place_lines(place, frame)[1]),
                        }
                    }
                    if place
                    else {}
                ),
                "subject_px": px,
            }
            for start, end, seg, px in segments
        ]
    if title:
        seconds = _subject_hull(samples, 0, TITLE_CARD_SECONDS)
        record["subject"]["title"] = list(seconds) if seconds else None
        layout, cost = _plan_title(
            title,
            frame,
            flag,
            replace(layout, stack_window=(0.0, TITLE_CARD_SECONDS)),
            place,
            seconds,
        )
        boxes = _title_boxes(title, frame, flag, layout)
        record["bands"]["title"] = {
            "box": list(boxes["title"]),
            "lines": len(layout.title_lines or (title,)),
            "align": layout.title_align,
            "flag_beside": layout.title_beside,
            "subject_px": cost,
        }
        if "flag" in boxes:
            record["bands"]["flag"] = {"box": list(boxes["flag"])}
    if quote:
        start, end = quote_window(TITLE_CARD_SECONDS if title else 0, quote_at)
        seconds = _subject_hull(samples, start, end)
        record["subject"]["quote"] = list(seconds) if seconds else None
        layout, cost, score = _plan_quote(
            quote, frame, replace(layout, stack_window=(start, end)), place, seconds,
            detail or _even_detail(quote, frame, place),
        )  # fmt: skip
        record["bands"]["quote"] = {
            "box": list(text_boxes(frame, quote=quote, layout=layout)["quote"]),
            "lines": len(quote_lines(quote, layout.quote_width)),
            "width": layout.quote_width,
            "align": layout.quote_align,
            "detail": round(score),
            "subject_px": cost,
        }
    return replace(layout, stack_window=None), record


def _window(filter_args: str, end: Optional[float]) -> Tuple[float, Optional[float]]:
    """``(start, end)`` seconds a filter's ``enable`` shows it (none: the whole reel)."""
    found = re.search(r"enable='([^']*)'", filter_args)
    if found:
        expr = found.group(1).replace(" ", "")
        lt = re.fullmatch(r"lt\(t,([0-9.]+)\)", expr)
        if lt:
            return 0.0, float(lt.group(1))
        gte = re.fullmatch(r"gte\(t,([0-9.]+)\)", expr)
        if gte:
            return float(gte.group(1)), end
        between = re.fullmatch(r"between\(t,([0-9.]+),([0-9.]+)\)", expr)
        if between:
            return float(between.group(1)), float(between.group(2))
    return 0.0, end


def _check_subject_clear(boxes, samples, record: dict) -> None:
    """The gate: raise :class:`SubjectCoveredError` when any burned rectangle the guard
    measured (``reel_safe_zone.check_filter_graph``'s boxes, whoever drew them) touches
    the subject's box over the seconds it is shown. Nothing that touches it is posted."""
    from .. import reel_subject

    touching = []
    for item in boxes:
        start, end = _window(item.filter, None)
        subject = _subject_hull(samples, start, end)
        box = _as_xyxy((item.box[0], item.box[1], item.box[2] - item.box[0],
                        item.box[3] - item.box[1]))  # fmt: skip
        if reel_subject.touches(box, subject):
            touching.append(f"{item.label} {list(box)} touches the subject {list(subject)}")
    record["subject_clear"] = not touching
    if touching:
        record["touching"] = touching
        raise SubjectCoveredError(
            "text would cover the clip's subject, so the reel is not posted: "
            + "; ".join(touching),
            record,
        )


def required_text_problems(*, title: str, place: str, flag: bool, vf: Optional[str] = None) -> list:
    """What a day reel lacks that every one must carry: the Day N title card, a place
    line, the country flag over the card and (when the filter graph ``vf`` is given)
    :data:`SITE_TEXT` in it. One sentence per missing item, ``[]`` when all are there.
    The pre-render gate: :func:`_process_one` runs it before any download is rendered,
    and :func:`burn_site_text` (``require_complete``) before the encode. Text on the
    subject or inside the platforms' interface is refused by the same burn
    (:func:`_check_subject_clear`, ``reel_safe_zone.check_filter_graph``)."""
    problems = []
    if not title:
        problems.append("no title card")
    if not place:
        problems.append("no place line (no county was found to show)")
    if not flag:
        problems.append("no country flag")
    if vf is not None and escape_ffmpeg_text(SITE_TEXT) not in vf:
        problems.append(f"no site text ({SITE_TEXT})")
    return problems


def burn_site_text(
    source: Path,
    output: Path,
    title: str = "",
    audio_filter: Optional[str] = None,
    place: str = "",
    country: Optional[str] = None,
    quote: str = "",
    report: Optional[dict] = None,
    require_complete: bool = False,
    quote_at: Optional[float] = None,
) -> Path:
    """Re-encode ``source`` with the site (and the title card, given a
    ``title``) burned in and all metadata stripped again. The sound is copied,
    or re-encoded through ``audio_filter`` (``reel_audio.fix_filter``) when one
    is given. Raises ``RuntimeError`` when ffmpeg fails, with nothing left at
    ``output``. ``country``'s flag (:func:`draw_flag`) goes over the title; one it
    has that this host cannot draw raises :class:`FlagUnavailableError`. A
    ``place`` that cannot be read on the real frame (:func:`fit_place_label`) is
    not burned, and why is put in ``report["place_note"]``. Every line goes where
    the clip's subject is not (:func:`plan_text_layout`), recorded in
    ``report["text_layout"]``; text that would still touch it raises
    :class:`SubjectCoveredError` before anything is encoded. With ``require_complete``
    (every day-reel render, :func:`_default_renderer`) a plan with no title card, place
    line, flag or site text is refused the same way (:func:`required_text_problems`)."""
    with tempfile.TemporaryDirectory(prefix="day-reel-flag-") as flags:
        flag = draw_flag(country, Path(flags)) if title else None
        return _burn_site_text(
            source, output, title, audio_filter, place, flag, quote, report, require_complete,
            quote_at=quote_at,
        )  # fmt: skip


def _flag_size(flag: Optional[Path], frame: Tuple[int, int]) -> Optional[Tuple[int, int]]:
    if flag is None:
        return None
    from PIL import Image

    with Image.open(flag) as image:
        flag_w = max(2, round(frame[0] * _FLAG_W / 2) * 2)
        return flag_w, max(2, round(flag_w * image.height / image.width))


@dataclass
class BurnPlan:
    """Everything the burn decided before it encodes: the frame, the place shown, the
    subject's samples, the layout and its record, the quote's scrim, the filter graph
    and the guard's boxes for every line in it."""

    frame: Tuple[int, int]
    place: str
    samples: list
    layout: "TextLayout"
    record: dict
    opacity: float
    vf: str
    boxes: list


def plan_burn(
    source: Path,
    title: str = "",
    place: str = "",
    flag: Optional[Path] = None,
    quote: str = "",
    report: Optional[dict] = None,
    quote_at: Optional[float] = None,
) -> BurnPlan:
    """Read ``source`` and lay out its text (:func:`plan_text_layout`) without encoding:
    what :func:`burn_site_text` burns, and what ``day_reel_text_check`` prints for a
    clip. Raises ``RuntimeError`` (``site text burn refused: ...``) for text that cannot
    be placed or read; it does not run the subject gate (:func:`_check_subject_clear`)."""
    from .. import reel_subject

    opacity = _QUOTE_SCRIM_FLOOR
    report = report if report is not None else {}
    frame = _frame_size(source)  # every box is placed in pixels on the real frame
    if place:
        # The place was fitted on a 9:16 frame when it was checked; on the real
        # frame it is read again, and never burned under the readable floor.
        place, note = fit_place_label(place, "", frame)
        if note:
            logger.warning("day reel place: %s", note)
            report["place_note"] = note
    # Where the subject is, frame by frame, before any line is placed (owner,
    # 2026-12-05: "find the focus of the reel deterministically and avoid those spots").
    # Every person or animal the COCO detector finds, sampled _SUBJECT_FPS a second.
    samples = [reel_subject.Sample(t, box) for t, box in find_subjects(source, frame)]
    start, end = quote_window(TITLE_CARD_SECONDS if title else 0, quote_at)

    def detail(layout: TextLayout) -> dict:
        lines = len(quote_lines(quote, layout.quote_width))
        return measure_quote_detail(source, *frame, lines, start, end - start, place, layout=layout)

    try:
        # All checked against the real footage before anything is encoded: each line
        # goes where the subject is not; the quote, of those bands, where the scene has
        # the least detail, then the scrim is the weakest that makes it readable there.
        layout, record = plan_text_layout(
            frame, samples, title=title, place=place, quote=quote,
            flag=_flag_size(flag, frame), detail=detail, quote_at=quote_at,
        )  # fmt: skip
        report["text_layout"] = record
        if quote:
            lines = len(quote_lines(quote, layout.quote_width))
            luma = measure_quote_luma(
                source, *frame, lines, start, end - start, layout.quote_top, layout
            )
            opacity = scrim_opacity(luma)
        vf = site_text_filter(
            title, place, flag, quote, quote_opacity=opacity, frame=frame, layout=layout,
            quote_at=quote_at,
        )  # fmt: skip
        # The guard: every drawtext and overlay in the graph, whoever added it, sits
        # inside the safe zone on a dark backing box at a readable size.
        boxes = reel_safe_zone.check_filter_graph(vf, *frame)
    except ValueError as exc:  # refused before any encode (SafeZoneError is a ValueError)
        raise RuntimeError(f"site text burn refused: {exc}") from None
    return BurnPlan(frame, place, samples, layout, record, opacity, vf, boxes)


def _burn_site_text(
    source: Path,
    output: Path,
    title: str,
    audio_filter: Optional[str],
    place: str,
    flag: Optional[Path],
    quote: str,
    report: Optional[dict] = None,
    require_complete: bool = False,
    quote_at: Optional[float] = None,
) -> Path:
    plan = plan_burn(source, title, place, flag, quote, report, quote_at=quote_at)
    if require_complete:
        bands = plan.record.get("bands", {})
        problems = required_text_problems(
            title="title" in bands and title, place="place" in bands and plan.place,
            flag="flag" in bands, vf=plan.vf,
        )  # fmt: skip
        if problems:
            raise RuntimeError("site text burn refused: " + "; ".join(problems))
    # The gate: none of it touches the subject, or nothing is encoded.
    _check_subject_clear(plan.boxes, plan.samples, plan.record)
    vf = plan.vf
    cmd = ["ffmpeg", "-y", "-nostats", "-loglevel", "error", "-i", str(source)]
    cmd += ["-vf", vf, "-map", "0:v:0", "-map", "0:a?"]
    if audio_filter:
        cmd += ["-af", audio_filter, "-c:a", "aac", "-b:a", REEL_AUDIO_BITRATE, "-ar", "48000"]
    else:
        cmd += ["-c:a", "copy"]
    cmd += ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p"]
    cmd += ["-map_metadata", "-1", "-movflags", "+faststart", str(output)]
    proc = subprocess.run(cmd, capture_output=True, text=True)  # noqa: S603 - fixed argv
    if proc.returncode != 0:
        Path(output).unlink(missing_ok=True)
        raise RuntimeError(f"site text burn failed (rc={proc.returncode}): {proc.stderr[-800:]}")
    return Path(output)


def _default_renderer(
    source: Path,
    output: Path,
    mask: Path,
    title: str = "",
    place: str = "",
    country: Optional[str] = None,
    quote: str = "",
    quote_at: Optional[float] = None,
) -> dict:
    """The privacy render, then the site (and the title card) burned over it, so
    every route that renders a day reel -- the Drive requests and any direct
    enqueue -- gets them. The same encode checks and fixes the sound
    (``reel_audio.plan_reel_audio``): rumble cut and one linear gain toward
    -14 LUFS; what it found is the evidence's ``audio``. Where each line went and the
    subject it keeps clear of is the evidence's ``text_layout`` (:func:`plan_text_layout`)."""
    from ..pipeline.photos.night_private_video import _render_private_video
    from ..pipeline.reel_audio import plan_reel_audio

    output = Path(output)
    blurred = output.with_name(f"{output.stem}.private{output.suffix}")
    report: dict = {}
    try:
        evidence = _render_private_video(source, blurred, mask)
        audio = plan_reel_audio(blurred)
        burn_site_text(
            blurred, output, title, audio.audio_filter, place=place, country=country,
            quote=quote, report=report, require_complete=True, quote_at=quote_at,
        )  # fmt: skip
    finally:
        blurred.unlink(missing_ok=True)
    if report.get("place_note"):  # the place could not be read on this frame: not burned
        shown = {"place_note": report["place_note"]}
    else:
        shown = {"place": place} if place else {}
    if quote:
        shown["quote"] = quote
    if quote_at is not None:
        shown["quote_window"] = list(quote_window(at=quote_at))
    if report.get("text_layout"):  # where each line went, and the subject it keeps clear of
        shown["text_layout"] = report["text_layout"]
    return {
        **evidence,
        "site_text": SITE_TEXT,
        "title_card": title,
        **shown,
        "audio": audio.evidence(),
    }


def stabilise_phone_clip(source: Path, work: Path) -> Tuple[Path, dict]:
    """The one function that stabilises a phone clip: OpenCV feature tracking and a
    smoothed camera path (no libvidstab), kept only when it measurably steadied the
    clip (``stabilize.stabilise_clip``). Raises ``RuntimeError`` on a clip it cannot
    read or encode, which :func:`prepare_phone_clip` turns into the clip as shot."""
    from ..pipeline.stabilize import stabilise_clip

    return stabilise_clip(source, work)


def grade_phone_clip(source: Path, work: Path) -> Tuple[Path, dict]:
    """The one function that grades a phone clip: the measured grade in its video
    mode (``clip_grade.grade_clip``)."""
    from ..pipeline.clip_grade import grade_clip

    return grade_clip(source, work)


def prepare_phone_clip(source: Path, work: Path) -> Tuple[Path, dict]:
    """A phone clip made ready for the privacy render: stabilised
    (:func:`stabilise_phone_clip`), then graded (:func:`grade_phone_clip`). The
    site text, title card and quote are burned after both (``_default_renderer``),
    so no overlay ever shakes or is cropped. Returns the file to render and the
    record of both steps, which goes into the reel's evidence as ``picture``. A
    photo reel never comes here: its stills were graded when the day was built.

    Both steps are enhancements, so both fail open: a step that cannot run here (an
    ffmpeg without lut3d) or that fails passes the clip on as it got it, with
    ``applied: False`` and the reason in its record (:func:`picture_note` puts it on
    the outcome line). A reel is never held or refused for its picture."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    source = Path(source)
    steady, stabilise = _fail_open("stabilise", stabilise_phone_clip, source, work)
    graded, grade = _fail_open("grade", grade_phone_clip, steady, work)
    if steady != source and graded != steady:
        steady.unlink(missing_ok=True)
    return graded, {"stabilise": stabilise, "grade": grade}


def _fail_open(step: str, run: Callable[[Path, Path], Tuple[Path, dict]], source, work):
    """``run(source, work)``, or ``source`` as it is and why when it can't."""
    try:
        return run(source, work)
    except Exception as exc:
        logger.warning("phone clip %s: not %sd, used as it is: %s", source.name, step, exc)
        return source, {"applied": False, "reason": f"not {step}d: {exc}"}


def picture_note(evidence: dict) -> str:
    """The outcome line's word on a phone clip's picture: each step that did not run
    because it could not (not a stabilise the gate turned down, which is a measured
    choice). Empty for a photo reel, or when both steps ran or chose not to."""
    picture = evidence.get("picture") if isinstance(evidence, dict) else None
    if not isinstance(picture, dict):
        return ""
    if picture.get("failed"):
        return f"phone clip used as shot: {picture['failed']}"
    said = []
    for step in ("stabilise", "grade"):
        record = picture.get(step)
        if isinstance(record, dict) and str(record.get("reason", "")).startswith(f"not {step}d:"):
            said.append(record["reason"])
    return "; ".join(said)


def audio_note(evidence: dict) -> str:
    """The outcome line's word on the reel's sound: what the render could not
    fix, or that it could not check. Empty when the sound is clean or fixed."""
    from ..pipeline.reel_audio import PROBLEM_TEXT, describe

    audio = evidence.get("audio") if isinstance(evidence, dict) else None
    if not isinstance(audio, dict):
        return ""
    if not audio.get("checked"):
        return f"sound not checked: {audio.get('error') or 'unknown error'}"
    unfixed = [p for p in audio.get("unfixed") or [] if p in PROBLEM_TEXT]
    return f"sound {describe(unfixed)}" if unfixed else ""


#: The CPU route (R19): the privacy render in a child with no GPU visible, so a
#: backlog render keeps the card and the reel never waits for it. Bounded inside
#: the dispatch cron's day-reels budget; a route that can't finish holds the reel.
CPU_RENDER_ENV = {"CUDA_VISIBLE_DEVICES": "", "REDACTCAM_ALLOW_CPU": "1", "REDACTCAM_DECODE": "cv2"}
CPU_RENDER_TIMEOUT_S = 20 * 60
#: The child's exit code for a privacy render that ran and failed (refused, as on the GPU).
CPU_RENDER_FAILED = 3


class CpuRouteError(RuntimeError):
    """The CPU route could not run the render at all: the reel is held, not refused."""


def render_on_cpu(source: Path, output: Path, mask: Path, **shown) -> dict:
    """:func:`_default_renderer` on the CPU, in a child process (``day_reel_cpu``)
    whose environment hides the GPU. A render that ran and failed raises
    ``RuntimeError`` (refused, as on the GPU); a child that could not run or
    finish raises :class:`CpuRouteError` (held for the next run)."""
    with tempfile.TemporaryDirectory(prefix="day-reel-cpu-") as tmp:
        result = Path(tmp) / "result.json"
        job = {"source": str(source), "output": str(output), "mask": str(mask)}
        job.update(shown=shown, result=str(result))
        argv = [sys.executable, "-m", "gomoveshift.publishing.day_reel_cpu", json.dumps(job)]
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, our own module
                argv,
                env={**os.environ, **CPU_RENDER_ENV},
                capture_output=True,
                text=True,
                timeout=CPU_RENDER_TIMEOUT_S,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            Path(output).unlink(missing_ok=True)
            raise CpuRouteError(f"GPU busy and the CPU render did not finish: {exc}") from None
        try:
            answer = json.loads(result.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            answer = {}
    if proc.returncode == 0 and isinstance(answer.get("evidence"), dict):
        return {**answer["evidence"], "render_device": "cpu"}
    Path(output).unlink(missing_ok=True)
    if proc.returncode == CPU_RENDER_FAILED and answer.get("error"):
        if isinstance(answer.get("text_layout"), dict):  # text on the subject: the same refusal
            raise SubjectCoveredError(f"{answer['error']} (CPU route)", answer["text_layout"])
        raise RuntimeError(f"{answer['error']} (CPU route)")
    tail = (proc.stderr or "").strip().splitlines()[-1:] or ["no output"]
    raise CpuRouteError(
        f"GPU busy and the CPU render could not run (exit {proc.returncode}): {tail[0]}"
    )


def _county_at(lat: float, lon: float) -> dict:
    """The county and state at a fix (the render's own shared reverse geocoder)."""
    from ..pipeline.gps_enrichment import _build_shared_geocoder

    geocoder = _build_shared_geocoder()
    if geocoder is None:
        raise RuntimeError("no reverse geocoder available")
    return geocoder.reverse_geocode_detailed(lat, lon) or {}


#: A GPX point stands for a clip's place only within this many seconds of its recording
#: time (owner, 2026-12-05); the nearest point further off is no evidence of where it was.
GPX_MATCH_MAX_S = 120


class PlaceNotFoundError(RuntimeError):
    """A phone clip has no GPS and the day's GPX does not place it: the reel is refused
    before any render, never given a guessed or typed county."""


def _gpx_fix(
    source: Path,
    gpx_dir: Optional[Path],
    clip_time: Optional[Callable[[Path], Optional[datetime]]],
) -> Tuple[Tuple[float, float], str]:
    """``((lat, lon), how)`` from the day's GPX at the clip's recording time (its
    container ``creation_time``), the GPX the journal-day photo placement reads
    (``photos.gpx_dir``, :mod:`journal_day.track`). Raises :class:`PlaceNotFoundError`
    naming what was missing."""
    from ..journal_day import track as tk

    lacks = "the clip has no GPS"
    if gpx_dir is None:
        raise PlaceNotFoundError(f"{lacks} and no GPX folder is set (photos.gpx_dir) to place it")

    def recorded(path: Path) -> Optional[datetime]:
        try:
            return tk.parse_time(tk.probe_creation_time(path))
        except (ValueError, RuntimeError):
            return None

    when = (clip_time or recorded)(Path(source))
    if when is None:
        raise PlaceNotFoundError(f"{lacks} and no recording time to look up in the GPX")
    points, _warnings = tk.load_track(tk.gpx_files(Path(gpx_dir)))
    if not points:
        raise PlaceNotFoundError(f"{lacks} and no GPX points were found in {gpx_dir}")
    match = points.match(when)
    if match is None or match.gap_s > GPX_MATCH_MAX_S:
        raise PlaceNotFoundError(
            f"{lacks} and no GPX point is within {GPX_MATCH_MAX_S} s of its recording "
            f"time {when.isoformat()}"
        )
    return (match.lat, match.lon), f"GPX {match.gap_s:.0f}s from {when.isoformat()}"


def checked_place(
    source: Path,
    place: str,
    *,
    locate: Optional[Callable[[Path], Optional[Tuple[float, float]]]] = None,
    county_of: Optional[Callable[[float, float], dict]] = None,
    places_fn: Optional[Callable[[str], list]] = None,
    fixes: Optional[list] = None,
    gpx_dir: Optional[Path] = None,
    clip_time: Optional[Callable[[Path], Optional[datetime]]] = None,
) -> Tuple[str, str]:
    """``(place to burn, note)`` for a reel, from the clip's own GPS (R6), else the
    day's GPX at the clip's recording time (:func:`_gpx_fix`, the note says how:
    ``GPX 0s from <time>``), else :class:`PlaceNotFoundError` (the reel is refused),
    by the
    rule the Shorts' place gate uses (``gps_enrichment.settlement_trace_problem``,
    #730/#733): a named town stands only within ``SHORT_PLACE_KM`` of the clip's
    fix; a county the fix is in stands; a bare country never does. Anything else,
    or no place named, burns the clip's county. With no county found, nothing is
    burned (and the pre-render gate, :func:`required_text_problems`, refuses the reel).
    What is chosen
    must also be readable (:func:`fit_place_label`): a place too long for two lines
    at the floor gives way to the county, and a county too long is not burned. The
    note (``""`` when the named place stands on the fix) says what changed and why;
    it goes on the outcome line, never silently."""
    from ..pipeline.gopro_gps import extract_location_coords
    from ..pipeline.gps_enrichment import settlement_trace_problem
    from ..pipeline.validation.content_gates import _place_name_key, bare_country_problem

    named = f"place {place!r}" if place else "no place named"
    fix = (locate or extract_location_coords)(Path(source))
    found_by = ""
    if fix is None:
        fix, found_by = _gpx_fix(source, gpx_dir, clip_time)
    lat, lon = float(fix[0]), float(fix[1])
    try:
        where = (county_of or _county_at)(lat, lon) or {}
    except Exception as exc:  # noqa: BLE001 -- fail closed: no county, no line
        logger.warning("day reel place: reverse geocode failed at %.5f,%.5f: %s", lat, lon, exc)
        where = {}
    county = str(where.get("county") or "").strip()
    state = str(where.get("state") or "").strip()
    instead = f"the clip's county {county!r} shown" if county else "none shown (no county found)"

    def readable(label: str, note: str) -> Tuple[str, str]:
        shown, fit_note = fit_place_label(label, county)
        how = f"place found by {found_by}" if found_by else ""
        return shown, "; ".join(n for n in (how, note, fit_note) if n)

    if not place:
        return readable(county, f"{named}; {instead}")
    if county and _place_name_key(place) == _place_name_key(county):
        return readable(place, "")
    if bare_country_problem(place):
        return readable(county, f"{named} names only a country; {instead}")
    if places_fn is None:
        from ..pipeline.forward_geocode import forward_geocode_place_hits as places_fn
    # A phone clip's location tag is one fix: the clip stood there for its length. A
    # photo reel passes its stills' ``fixes``: the town may stand near any of them.
    spots = list(fixes) if fixes else [(lat, lon)]
    if len(spots) == 1:
        spots = spots * 2
    points = [{"time": float(i), "lat": a, "lon": b} for i, (a, b) in enumerate(spots)]
    dom = SimpleNamespace(name=place, county=county, state=state)
    problem = settlement_trace_problem(dom, points, places_fn, rank="day reel")
    if problem is None:
        return readable(place, "")
    return readable(county, f"{named} not at the clip ({problem}); {instead}")


def _place_without_gps(
    place: str, named: str, places_fn: Optional[Callable[[str], list]]
) -> Tuple[str, str]:
    """``(place to burn, note)`` for a clip with no GPS fix (a ``photos reel`` render).
    A named county or broader area (:func:`names_county_or_broader`) stands: it claims
    only that the footage is somewhere inside it. A town, or anything the geocoder
    can't show is a county or broader, needs a fix, so nothing is burned. Either way
    the note says so."""
    from ..pipeline.validation.content_gates import bare_country_problem

    no_gps = "the clip has no GPS"
    if not place:
        return "", f"{named}; none shown: {no_gps} to check a place against"
    if bare_country_problem(place):
        return "", f"{named} names only a country; none shown: {no_gps}"
    broad, why = names_county_or_broader(place, places_fn)
    if broad:
        # #832's floor: no GPS, so no county to fall back on; too long is not burned.
        shown, fit_note = fit_place_label(place, "")
        note = f"{named} shown without a GPS check: {no_gps}, and it names a county or broader area"
        return shown, "; ".join(n for n in (note, fit_note) if n)
    return "", f"{named}; none shown: {no_gps}, and a town needs it ({why})"


def _still_fixes(stills_gps: list) -> list:
    """The photo reel stills' GPS fixes, in still order (no fix, or 0,0, left out)."""
    fixes = [
        (float(g["lat"]), float(g["lon"]))
        for g in stills_gps
        if isinstance(g, dict) and g.get("lat") is not None and g.get("lon") is not None
    ]
    return [f for f in fixes if f != (0.0, 0.0)]


def clip_county(
    source: Optional[Path] = None,
    fixes: Optional[list] = None,
    *,
    locate: Optional[Callable[[Path], Optional[Tuple[float, float]]]] = None,
    county_of: Optional[Callable[[float, float], dict]] = None,
    gpx_dir: Optional[Path] = None,
    clip_time: Optional[Callable[[Path], Optional[datetime]]] = None,
) -> str:
    """The clip's county by the lookup :func:`checked_place` burns from: a photo reel's
    first still fix (``fixes``), else the clip's own GPS, else the day's GPX at its
    recording time; reverse geocoded. ``""`` when none is found (a quote naming a place
    is then refused: :func:`quote_place_problems`)."""
    from ..pipeline.gopro_gps import extract_location_coords

    fix = fixes[0] if fixes else None
    if fix is None and source is not None:
        fix = (locate or extract_location_coords)(Path(source))
        if fix is None:
            try:
                fix, _how = _gpx_fix(Path(source), gpx_dir, clip_time)
            except PlaceNotFoundError:
                return ""
    if fix is None:
        return ""
    try:
        where = (county_of or _county_at)(float(fix[0]), float(fix[1])) or {}
    except Exception as exc:  # noqa: BLE001 -- fail closed: no county, a placed quote refused
        logger.warning("day reel quote: reverse geocode failed at %s: %s", fix, exc)
        return ""
    return str(where.get("county") or "").strip()


def quote_place_problems(
    request: "DayReelRequest", county: Callable[[], str], gazetteer: Optional[Path]
) -> list:
    """Why the request's quote may not be burned on this clip; [] when it may (or there
    is no quote). Its words and shown title may name a place only in the clip's county
    (``county()``, asked only when it names one): the record's ``places`` and a scan
    against ``gazetteer`` (``photos.gazetteer``), by :mod:`.quote_places`. The render's
    own check, so a quote entered by hand can't slip past ``reel_quote pick``."""
    if not request.quote:
        return []
    _named, found = quote_places.check(
        request.quote, request.quote_source or {}, county=county, gazetteer=gazetteer
    )
    return found


def checked_place_from_stills(
    stills_gps: list,
    place: str,
    *,
    county_of: Optional[Callable[[float, float], dict]] = None,
    places_fn: Optional[Callable[[str], list]] = None,
) -> Tuple[str, str]:
    """``(place to burn, note)`` for a photo reel, from its stills' GPS (the plan's
    per-still records: a camera fix, ``exif``, or a Google Photos map pin) by the
    same rule as :func:`checked_place`: a named town stands only within
    ``SHORT_PLACE_KM`` of one of the stills' fixes, the county of the first fix
    stands, a bare country never does; anything else burns that county. With no
    still placed by GPS it falls back as a clip with no GPS does (a named county or
    broader area stands, else none). The note names how many fixes were map pins."""
    fixes = _still_fixes(stills_gps)
    pins = sum(
        1 for g in stills_gps if isinstance(g, dict) and g.get("source") == "google-photos-pin"
    )
    if not fixes:
        named = f"place {place!r}" if place else "no place named"
        burned, note = _place_without_gps(place, named, places_fn)
        return burned, note.replace("the clip has no GPS", "no reel still has GPS")
    burned, note = checked_place(
        Path("photo-reel"),
        place,
        locate=lambda _source: fixes[0],
        county_of=county_of,
        places_fn=places_fn,
        fixes=fixes,
    )
    source = f"{len(fixes)} of {len(stills_gps)} still(s) placed by GPS"
    if pins:
        source += f", {pins} of them by Google Photos map pin"
    return burned, f"{note}; {source}" if note else ""


def names_county_or_broader(
    place: str, places_fn: Optional[Callable[[str], list]] = None
) -> Tuple[bool, str]:
    """``(True, "")`` when ``place`` names a county or a broader area inside a country
    (a state, province or region), by the geocoder's own kind for it; else ``(False,
    why)``. Any location: nothing here names a country's counties. The name before the
    first comma must match a hit exactly (``"Sullivan County, Tennessee"``), every
    exact hit that is a settlement or boundary must be such an area
    (``forward_geocode.BROAD_AREA_KINDS``), and at least one must be. A town or
    townland sharing the name, a hit of unknown kind, no hits or a failing geocoder:
    not shown to be one (fail closed, treated as a town)."""
    from ..pipeline.forward_geocode import BROAD_AREA_KINDS
    from ..pipeline.validation.content_gates import _place_name_key

    if places_fn is None:
        from ..pipeline.forward_geocode import forward_geocode_place_hits as places_fn
    key = _place_name_key(place.split(",")[0])
    try:
        hits = list(places_fn(place) or [])
    except Exception as exc:  # noqa: BLE001 -- not shown to be a county: treated as a town
        return False, f"the geocoder failed: {exc}"
    exact = [h for h in hits if _place_name_key(h[0]) == key]
    kinds = []
    for hit in exact:
        if len(hit) < 5:
            return False, "the geocoder gave no kind for it"
        if str(hit[3]) in ("place", "boundary"):
            kinds.append(str(hit[4]))
    unbroad = sorted({k for k in kinds if k not in BROAD_AREA_KINDS})
    if unbroad:
        return False, f"the geocoder has it as {', '.join(unbroad) or 'a place'}"
    if not kinds:
        # The forward geocoder answers [] for an unreachable server too (it logs that),
        # so this never claims the place is unknown.
        return False, "the geocoder gave no county or broader area of that name, or was unreachable"
    return True, ""


def _default_location_check(path: Path) -> bool:
    from ..pipeline.photos.night_private_video import _location_metadata_absent

    return _location_metadata_absent(path)


def _key(name: str) -> str:
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:16]


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2, sort_keys=True, default=str)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _default_register_tracking(project: str, index: int, file: str, duration_sec: float) -> None:
    from ..tracking import TrackingStore

    TrackingStore().register_short(project, index, file=file, duration_sec=duration_sec)


def _register_tracking_safely(register: Callable, project: str, short: dict) -> Optional[str]:
    """Give the reel a tracking record, so the publish step can store its
    platform ids and ``metrics collect`` and the growth review can see it.

    ``enqueue-plan --apply`` does the same for drive Shorts
    (``cli.handlers.enqueue_plan._register_enqueued_shorts_in_tracking``);
    this route enqueued straight from its sidecar and so had no record, which
    left every published reel's ids unregistered. Never fails the reel: it is
    already queued. Returns a note on failure."""
    media = short.get("media") or {}
    try:
        register(
            project,
            int(short.get("short_index", 0)),
            str(media.get("path") or ""),
            float(media.get("duration_seconds") or 0.0),
        )
    except Exception as exc:  # noqa: BLE001 -- tracking must never undo a queued reel
        return f"tracking record not written: {exc}"
    return None


_HOLD_DIRS = {LINK_HOLD_KIND: "held_for_link", PHOTO_HOLD_KIND: "held_for_photo_post"}


def _held_path(state_dir: Path, name: str, kind: str = LINK_HOLD_KIND) -> Path:
    """When a request was first held (for its journal link, or for its photo post).
    Not in ``requests/``: a ledger file there means the request is finished."""
    return state_dir / _HOLD_DIRS[kind] / f"{_key(name)}.json"


def _hold_for_photo_post(
    state_dir: Path, request: DayReelRequest, now_utc: str, why: str
) -> Outcome:
    """Hold a reel whose day's photo post is not live yet (or can't be read): the
    reel goes out about three hours after it, never before and never guessed."""
    return _hold_for_link(state_dir, request, now_utc, why, kind=PHOTO_HOLD_KIND)


def _hold_for_link(
    state_dir: Path, request: DayReelRequest, now_utc: str, why: str, kind: str = LINK_HOLD_KIND
) -> Outcome:
    """Hold a reel whose journal day is not live yet. No ledger is written, so
    the next run looks again. A journal-link hold raises one health incident past
    ``LINK_HOLD_INCIDENT_AFTER``, so a trip missing from the site's list does not wait
    silently; a photo-post hold (an unusable ``photo_post_at`` or cadence, a fault only a
    person fixes) raises it on the first run."""
    path = _held_path(state_dir, request.name, kind)
    now = datetime.fromisoformat(now_utc)
    try:
        first_held_at = json.loads(path.read_text(encoding="utf-8"))["first_held_at"]
        since = datetime.fromisoformat(first_held_at)
    except (OSError, ValueError, KeyError, TypeError):
        first_held_at, since = now_utc, now
        record = {"name": request.name, "recording_date": request.recording_date}
        _write_json(path, {**record, "first_held_at": first_held_at})
    if kind == PHOTO_HOLD_KIND:
        reason = (
            f"not booked yet ({why}): the reel posts about {_gap_hours()} h after its day's "
            f"photo post went live, at a calendar slot; held since {first_held_at}"
        )
    else:
        reason = (
            f"no journal day link for {request.recording_date} yet ({why}): the journal day "
            f"goes up first; held since {first_held_at}"
        )
    if kind == PHOTO_HOLD_KIND or now - since >= LINK_HOLD_INCIDENT_AFTER:
        _raise_link_hold_incident(request, first_held_at, why, kind)
        reason += "; health incident raised"
    return Outcome(request.name, "held", reason)


def _hold_ambiguous(group) -> Outcome:
    """Held, never refused: no ledger is written, so once the extra copy is gone the
    next run reads the one file left."""
    return Outcome(group[0], "held", drive_names.refusal(f"day reel request {group[0]}", [group]))


def _sync_ambiguous_incidents(clashes, now_utc: str) -> None:
    """One open ``day_reel_ambiguous_name`` incident per clash, deduped on its key; a
    clash that is gone has its incident closed. A failed write never stops the run."""
    from ..health.store import (
        default_data_root,
        default_incidents_dir,
        load_all,
        new_incident,
        safe_name,
        utc_iso,
        write_row,
    )

    wanted = {
        f"{AMBIGUOUS_NAME_KIND}:{drive_names.name_key(group[0], copies=True)}": group
        for group in clashes
    }
    try:
        incidents_dir = default_incidents_dir(default_data_root())
        rows, _bad = load_all(incidents_dir)
        open_rows = {
            r.get("key"): r
            for r in rows
            if r.get("kind") == AMBIGUOUS_NAME_KIND and not r.get("resolved_at")
        }
        for key, row in open_rows.items():
            if key not in wanted:
                write_row(incidents_dir, {**row, "resolved_at": utc_iso()})
        for key, group in wanted.items():
            if key in open_rows and open_rows[key].get("names") == group:
                continue
            write_row(
                incidents_dir,
                new_incident(
                    AMBIGUOUS_NAME_KIND,
                    key,
                    f"{safe_name(key)}.json",
                    now_utc,
                    names=group,
                    detail=drive_names.refusal(f"Day reel request {group[0]}", [group]),
                ),
            )
    except OSError as exc:
        logger.warning("could not record the ambiguous request name incident: %s", exc)


def _gap_hours() -> str:
    return f"{day_reel_schedule.PHOTO_POST_GAP.total_seconds() / 3600:g}"


def _raise_link_hold_incident(
    request: DayReelRequest, first_held_at: str, why: str, kind: str = LINK_HOLD_KIND
) -> None:
    """One open ``day_reel_held_for_link`` incident per request, deduped on its key the
    way ``enqueue_from_plan._raise_refusal_incident`` is: a new cause replaces the row.
    A failed write never stops the run."""
    from ..health.store import (
        default_data_root,
        default_incidents_dir,
        load_all,
        new_incident,
        safe_name,
        write_row,
    )

    key = f"{kind}:{request.name}"
    if kind == PHOTO_HOLD_KIND:
        detail = (
            f"Day reel {request.name} (filmed {request.recording_date}) is held, "
            f"with no post time: {why}. The reel posts about "
            f"{_gap_hours()} h after the day's photo post goes live; fix the request's "
            "photo_post_at or the brand schedule, or check the day's photo post."
        )
    else:
        detail = (
            f"Day reel {request.name} (filmed {request.recording_date}) has waited over "
            f"24 h for its journal day link: {why}. Publish the journal day (a draft day goes "
            "public on the day's Approve; its trip must be in gomoveshift.com/journal-trips"
            ".json), or give the request a journal_url."
        )
    try:
        incidents_dir = default_incidents_dir(default_data_root())
        rows, _bad = load_all(incidents_dir)
        prior = next((r for r in rows if r.get("key") == key and not r.get("resolved_at")), None)
        if prior is not None and prior.get("cause") == why:
            return
        row = new_incident(
            kind,
            key,
            f"{kind}_{safe_name(request.name)}.json",
            first_held_at,
            request=request.name,
            recording_date=request.recording_date,
            video_file_id=request.video_file_id,
            cause=why,
            detail=detail,
        )
        write_row(incidents_dir, row)
    except OSError as exc:
        logger.warning("could not record the held-for-link incident %s: %s", key, exc)


def _resolve_link_hold_incident(name: str, kind: str = LINK_HOLD_KIND) -> None:
    """The request is finished: close its open held-for-link (or ``kind``) incident."""
    from ..health.store import (
        default_data_root,
        default_incidents_dir,
        load_all,
        utc_iso,
        write_row,
    )

    key = f"{kind}:{name}"
    try:
        incidents_dir = default_incidents_dir(default_data_root())
        for row in load_all(incidents_dir)[0]:
            if row.get("key") == key and not row.get("resolved_at"):
                write_row(incidents_dir, {**row, "resolved_at": utc_iso()})
    except OSError as exc:
        logger.warning("could not resolve the held-for-link incident %s: %s", key, exc)


def process_requests(
    drive,
    *,
    state_dir: Path,
    storage_path: Path,
    apply: bool,
    now_utc: str,
    privacy_reporter: Callable = _default_privacy_reporter,
    renderer: Callable = _default_renderer,
    location_check: Callable[[Path], bool] = _default_location_check,
    gpu_lock: Callable = shared_gpu_lock,
    journal_link: Callable[[str], Optional[str]] = lookup_journal_link,
    register_tracking: Callable = _default_register_tracking,
    trip_country_lookup: Callable[[str, str], Optional[str]] = lookup_trip_country,
    photo_post_live: Callable[[str], Optional[datetime]] = day_reel_schedule.photo_post_live_at,
    cadence: Callable = day_reel_schedule.default_cadence,
    cpu_renderer: Callable = None,
    place_check: Callable[[Path, str], Tuple[str, str]] = None,
    day_public: Callable[[str], bool] = None,
    photo_reel_renderer: Callable[[Path, Path, Path], Path] = None,
    stills_place_check: Callable[[list, str], Tuple[str, str]] = None,
    meta_photo_post: Optional[Callable[[str], Optional[datetime]]] = None,
    picture_steps: Optional[Callable[[Path, Path], Tuple[Path, dict]]] = None,
    gpx_dir: Optional[Path] = None,
    gazetteer: Optional[Path] = None,
    quote_county: Optional[Callable[[Optional[Path], list], str]] = None,
) -> list:
    """Handle every request in the folder once. ``gpx_dir`` (``photos.gpx_dir``) is the
    day's GPX a phone clip with no GPS is placed from (:func:`checked_place`). Returns one :class:`Outcome`
    per request. A dry run (``apply=False``) reads and validates requests
    only: no download, no render, no file written. ``journal_link`` returns the
    reel's journal day link, or None or ``JournalLinkMissingError`` (saying why) to hold it.
    ``trip_country_lookup`` gives the trip's country for a request that names
    none (a Drive request); any failure there is logged and the card has no flag.
    ``photo_post_live(link)`` is when the day's photo post went live (None, or
    ``PhotoPostUnknownError`` saying why, holds the reel); ``cadence()`` is the brand
    cadence its slot comes from. While ``gpu_lock`` is busy (a backlog render) the
    reel renders through ``cpu_renderer`` instead of waiting. ``place_check(source,
    place)`` gives the place to burn and a note (:func:`checked_place`).
    ``day_public(link)`` says whether the reel's journal day is public on the site
    (:func:`journal_day_public`). A draft day, or one that can't be read, does not stop
    the render: the reel is queued with a ``day_not_public`` alert recorded at once, and
    the drain's gate holds it until the day is public, so its link never goes out before
    the page it points at -- and the day's approval can cover the reel too.

    The reel renders and queues as soon as its inputs exist (the request, its journal
    day link, the source video); only its SLOT waits for the day's photo post. The
    photo post's time comes from the spool, then Meta (``meta_photo_post(link)``,
    ``day_reel_live.build_photo_post_lookup``) when the spool has no row, then the
    request's owner-stated ``photo_post_at``. While none says it is live the reel is
    queued with its slot waiting (``day_reel_gate.AWAITING_PHOTO_POST``; the drain holds
    it, ``dispatch-queue`` books the slot once the photo post is live); a time that
    can't be read records a ``photo_post_unknown`` alert, never a guess.

    A photo reel (``reel_plan_sha256``) is rendered by ``photo_reel_renderer(plan,
    stills_dir, output)`` (``reel_plan.render_from_plan``) from the plan journal-day wrote
    before the Approve, and nothing else; its place line is checked against its stills'
    GPS by ``stills_place_check(gps records, place)`` (:func:`checked_place_from_stills`).
    A phone clip is stabilised and graded by ``picture_steps(source, work)``
    (:func:`prepare_phone_clip`) before its privacy render.

    A quote is burned only when the places its words and title name lie in the clip's
    county (:func:`quote_place_problems`, against ``gazetteer``, ``photos.gazetteer``):
    ``quote_county(source, still fixes)`` gives that county (:func:`clip_county`). A
    quote that fails refuses the reel before its render."""
    cpu_renderer = cpu_renderer or render_on_cpu
    day_public = day_public or journal_day_public
    place_check = place_check or checked_place
    state_dir = Path(state_dir)
    outcomes = []
    privacy: Optional[dict] = None
    from ..operator_hold import publish_hold  # the operator's hold: nothing new goes out

    operator_hold = publish_hold() if apply else None
    names = list(drive.list_requests())
    # The gate before any read: a request name that more than one file answers to is
    # never read (rclone would take one copy by chance), so neither copy is rendered.
    clashes = drive_names.ambiguous(names, copies=True)
    blocked = {name for group in clashes for name in group}
    outcomes.extend(_hold_ambiguous(group) for group in clashes)
    if apply:
        _sync_ambiguous_incidents(clashes, now_utc)
    for name in names:
        if name in blocked:
            continue
        ledger = state_dir / "requests" / f"{_key(name)}.json"
        if ledger.exists():
            prior = json.loads(ledger.read_text(encoding="utf-8"))
            outcomes.append(Outcome(name, "done", f"{prior.get('state')} earlier"))
            continue
        if operator_hold:
            outcomes.append(Outcome(name, "held", operator_hold))
            continue
        try:
            request = parse_request(name, drive.read_request(name))
        except ValueError as exc:
            if not apply:
                outcomes.append(Outcome(name, "would-refuse", str(exc)))
                continue
            _write_json(ledger, {"name": name, "state": "refused", "reason": str(exc)})
            outcomes.append(Outcome(name, "refused", str(exc)))
            continue
        if not apply:
            outcomes.append(
                Outcome(
                    name, "would-process", f"{request.video_file_id} -> {list(request.platforms)}"
                )
            )
            continue

        if privacy is None:  # recorded only: blur is disabled by owner 2026-12-05, nothing holds
            privacy = privacy_reporter()
        # Before the download and render, so a held reel costs one small GET an hour.
        try:
            link = request.journal_url or journal_link(request.recording_date)
            why = "the journal day lookup found no link"
        except JournalLinkMissingError as exc:
            link, why = None, str(exc)
        if not link:
            outcomes.append(_hold_for_link(state_dir, request, now_utc, why))
            continue
        try:
            title_card_text(request, link)
        except ValueError as exc:
            outcomes.append(_refuse(ledger, request, f"not queued: {exc}"))
            continue
        booking = _reel_slot(
            request, link, now_utc, photo_post_live, cadence, _taken_slots(storage_path),
            meta_photo_post,
        )  # fmt: skip
        slot, why, photo_live_at = booking.slot, booking.note, booking.live
        if slot is None:
            outcomes.append(_hold_for_photo_post(state_dir, request, now_utc, why))
            continue
        if why:  # how the slot was found, or why it waits: said on the outcome line
            logger.info("day reel %s: %s", name, why)
        country = request.country
        if country is None:
            country = _trip_country_or_none(trip_country_lookup, request, link)
        common = dict(
            ledger=ledger,
            work=state_dir / "reels" / _key(name),
            storage_path=Path(storage_path),
            now_utc=now_utc,
            privacy=privacy,
            location_check=location_check,
            link=link,
            register_tracking=register_tracking,
            country=country,
            scheduled_at_utc=slot,
            place_check=place_check,
            photo_reel_renderer=photo_reel_renderer,
            stills_place_check=stills_place_check,
            slot_note=why,
            slot_basis={
                "basis": booking.basis,
                "photo_live_at": photo_live_at.isoformat() if photo_live_at else "",
                "photo_post_at": request.photo_post_at,
                "floor_at": request.at,
                "unknown": booking.unknown,
                "error": booking.error,
            },
            day_public=day_public,
            picture_steps=picture_steps,
            gpx_dir=gpx_dir,
            gazetteer=gazetteer,
            quote_county=quote_county,
        )
        try:
            with gpu_lock():
                outcome = _process_one(drive, request, renderer=renderer, **common)
        except GpuLockBusyError as exc:
            # R19: a day reel never waits behind a backlog render's GPU lock, and the
            # render keeps the card: this reel's privacy pass runs on the CPU instead.
            logger.info("day reel %s: GPU lock busy (%s); rendering on the CPU", name, exc)
            outcome = _process_one(
                drive, request, renderer=cpu_renderer, route="rendered on the CPU", **common
            )
        for kind in (LINK_HOLD_KIND, PHOTO_HOLD_KIND):
            held = _held_path(state_dir, name, kind)
            if ledger.exists() and held.exists():
                held.unlink()
                _resolve_link_hold_incident(name, kind)
        outcomes.append(outcome)
    return outcomes


def _taken_slots(storage_path) -> set:
    """The slots other day reels already hold, so two reels never share one."""
    conn = open_queue_db(Path(storage_path))
    try:
        return day_reel_schedule.taken_slots(conn)
    finally:
        conn.close()


@dataclass(frozen=True)
class ReelBooking:
    """What :func:`_reel_slot` found. ``slot`` None holds the reel (``note`` says why);
    with ``basis`` :data:`day_reel_gate.AWAITING_PHOTO_POST` the reel is queued now at a
    placeholder ``slot`` (the earliest it could ever take) and its slot is booked once
    the photo post is live; ``unknown`` is why the photo post's time can't be read."""

    slot: Optional[str]
    note: str
    live: Optional[datetime] = None
    basis: str = "spool"
    unknown: Optional[str] = None
    #: the failed read itself, so a refused Meta token pauses Facebook (queue_time)
    error: Optional[BaseException] = None


def _reel_slot(
    request: DayReelRequest,
    link: str,
    now_utc: str,
    photo_post_live: Callable,
    cadence: Callable,
    taken: Iterable[datetime] = (),
    meta_photo_post: Optional[Callable[[str], Optional[datetime]]] = None,
) -> ReelBooking:
    """The reel's slot: about three hours after its photo post went live, at a free
    brand slot, never "now" (R11, R2).

    The live time is the spool's (``photo_post_live``); when the spool was read and has
    no published row, Meta's (``meta_photo_post``); only then the request's
    ``photo_post_at`` (the owner's word, for a photo post published from a browser), and
    ``note`` says which. While none says the photo post is live -- or its time can't be
    read (``unknown``), never guessed -- the reel still renders and queues, its slot
    waiting (:data:`day_reel_gate.AWAITING_PHOTO_POST`) at the earliest slot it could
    take. An owner-stated time that is not a time, or a cadence that can't be read,
    holds the reel (``slot`` None)."""
    now = datetime.fromisoformat(now_utc)
    now = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    requested = datetime.fromisoformat(request.at) if request.at else None
    note, basis, unknown, error = "", "spool", None, None
    try:
        live = photo_post_live(link)
        if live is None and meta_photo_post is not None:
            live = day_reel_schedule.meta_photo_post_time(meta_photo_post, link)
            if live is not None:
                basis = "meta"
                note = f"photo post live time {live.isoformat()} read from Meta"
    except day_reel_schedule.PhotoPostUnknownError as exc:
        live, unknown, error = None, str(exc), exc
    if live is None and unknown is None and request.photo_post_at is not None:
        try:
            stated = day_reel_schedule.owner_stated_time(request.photo_post_at)
        except ValueError as exc:
            return ReelBooking(None, f"photo_post_at can't be used: {exc}")
        if stated <= now:
            live, basis = stated, "owner_stated"
            note = (
                f"photo post live time {stated.isoformat()} is owner-stated (photo_post_at): "
                "no published row for the day in the media bridge spool"
            )
    try:
        if live is not None:
            slot = day_reel_schedule.reel_slot(live, now, cadence(), requested, taken)
            return ReelBooking(slot.isoformat(), note, live, basis)
        # Its slot waits: queued now at the earliest slot it could ever take.
        placeholder = day_reel_schedule.reel_slot(now, now, cadence(), requested, taken)
    except Exception as exc:  # noqa: BLE001 -- an unreadable cadence holds, never posts "now"
        return ReelBooking(None, f"no calendar slot for the reel: {exc}")
    why = unknown or f"no published photo post links {link} yet"
    return ReelBooking(
        placeholder.isoformat(),
        f"queued; its slot waits for the day's photo post ({why}): it posts about "
        f"{_gap_hours()} h after it, at a calendar slot",
        None,
        day_reel_gate.AWAITING_PHOTO_POST,
        unknown,
        error,
    )


def _record_basis(conn, project: str, basis: dict, now_utc: str) -> None:
    day_reel_gate.record_slot_basis(
        conn, project, basis=basis["basis"], photo_live_at=basis["photo_live_at"],
        photo_post_at=basis.get("photo_post_at"), now=now_utc, floor_at=basis.get("floor_at"),
    )  # fmt: skip


def _record_slot_basis_safely(
    storage_path: Path, project: str, basis: dict, now_utc: str
) -> Optional[str]:
    """Record what the queued reel's slot was booked on. Never fails the reel (it is
    queued); without the record a late approval holds as before. Returns a note on
    failure."""
    try:
        conn = open_queue_db(storage_path)
        try:
            _record_basis(conn, project, basis, now_utc)
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 -- the reel is queued; a late approval holds instead
        return f"booking basis not recorded: {exc}"
    return None


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


#: The burn's version: bump it when the same inputs would burn differently (layout,
#: font, how a label is fitted), so an approval never carries across that change.
RENDER_VERSION = "day-reel-burn/2"
#: Beside a finished render: what it was made from, so a pass run again over the same
#: photo reel plan takes the file as it is (:func:`_reusable_render`).
RENDER_INPUTS_NAME = "render-inputs.json"
#: The render's own record (its evidence) of the text it actually burned.
BURNED_KEYS = ("title_card", "place", "quote", "site_text")


def burned_labels(evidence: Any) -> Dict[str, Any]:
    """The on-screen text the render reports it burned (``None`` for what it does
    not report): the fitted label, which can differ from the one asked for."""
    evidence = evidence if isinstance(evidence, dict) else {}
    return {key: evidence.get(key) for key in BURNED_KEYS}


def render_inputs_sha256(
    *,
    source_sha: str,
    shown: Mapping,
    request: "DayReelRequest",
    link: str,
    platforms,
    burned: Optional[Mapping] = None,
) -> str:
    """One digest of everything a day reel's render is made from: the source video's
    bytes, what is asked to be burned on it (title card, place, quote, flag), what the
    render reports it actually burned (``burned``, :func:`burned_labels`: a place that
    no longer fits shows the county or nothing), the burn's :data:`RENDER_VERSION`,
    its words on every platform, its journal link and where it goes. Two renders with
    the same digest differ only in their encode (``day_reel_gate.rerendered`` carries
    the approval)."""
    inputs = {
        "source_sha256": source_sha,
        "shown": dict(sorted(shown.items())),
        "burned": dict(sorted((burned or {}).items())),
        "render_version": RENDER_VERSION,
        "caption": request.caption,
        "recording_date": request.recording_date,
        "link": link,
        "platforms": sorted(platforms),
    }
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode("utf-8")).hexdigest()


def reel_quote_at(request: "DayReelRequest") -> Optional[float]:
    """When the quote starts on a reel with shots (centred in ``quote_shot``), else None."""
    if not request.quote_shot:
        return None
    return reel_sights.quote_start_for(
        request.quote_shot, request.shots, card_seconds=TITLE_CARD_SECONDS,
        gap=QUOTE_GAP_SECONDS, seconds=QUOTE_SECONDS,
    )  # fmt: skip


def reel_render_inputs(
    request: "DayReelRequest", link: str, source_sha: str, country: Optional[str]
) -> dict:
    """What a local reel video's finished render is made from: the source's bytes and
    the words and look burned over it. The journal-day preview renders from exactly
    this and records it; the queue step computes it again from the request and
    refuses a reel whose inputs differ (:func:`reel_render_inputs_sha256`)."""
    return {
        "source_sha256": source_sha,
        "title": title_card_text(request, link),
        "place": request.place,
        "country": country or "",
        "quote": request.quote_shown if request.quote else "",
        "quote_at": reel_quote_at(request),
        "render_version": RENDER_VERSION,
    }


def reel_render_inputs_sha256(inputs: Mapping) -> str:
    return hashlib.sha256(json.dumps(dict(inputs), sort_keys=True).encode("utf-8")).hexdigest()


def _shown_text(request: "DayReelRequest", link: str, place: str, country: Optional[str]) -> dict:
    """What the privacy render is asked to burn: the title card, the place, the quote."""
    shown = {"title": title_card_text(request, link)}
    if place:
        shown["place"] = place
    if request.quote:
        shown["quote"] = request.quote_shown
    if request.quote_shot:
        shown["quote_at"] = reel_quote_at(request)
    if country is not None:
        shown["country"] = country
    return shown


def _photo_render_key(request: "DayReelRequest", shown: Mapping, country: Optional[str]) -> str:
    """What a photo reel's finished render is made from: its plan (pinned by sha256, so
    the stills too), the words burned over it and the burn's :data:`RENDER_VERSION`."""
    inputs = {
        "reel_plan_sha256": request.reel_plan_sha256,
        "shown": dict(sorted(shown.items())),
        "country": country or "",
        "quote_shot": request.quote_shot,
        "render_version": RENDER_VERSION,
    }
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode("utf-8")).hexdigest()


def _prior_render(work: Path) -> Optional[dict]:
    """The record beside an earlier pass's finished render when it is whole and still
    describes the file there (its sha256), else None: a missing, unreadable or
    mismatched record means the reel is rendered again, never trusted."""
    output, record = work / RENDER_NAME, work / RENDER_INPUTS_NAME
    try:
        doc = json.loads(record.read_text(encoding="utf-8"))
        if not (
            isinstance(doc, dict)
            and isinstance(doc.get("key"), str)
            and isinstance(doc.get("evidence"), dict)
            and isinstance(doc.get("source_sha256"), str)
            and output.is_file()
            and output.stat().st_size > 0
            and doc.get("output_sha256") == _file_sha256(output)
        ):
            return None
    except (OSError, ValueError):
        return None
    return doc


def _note_rerender(conn, project: str, media_sha: str, inputs_sha: str, now_utc: str) -> str:
    """Record this render's inputs, and when the reel was approved as another render,
    carry the approval (a re-encode) or ask for it again, with an alert at once
    (``queue_time.RERENDERED``). Returns what to say on the outcome line, or ""."""
    found = day_reel_gate.rerendered(
        conn, project, media_sha256=media_sha, inputs_sha256=inputs_sha, now=now_utc
    )
    day_reel_gate.record_render(
        conn, project, media_sha256=media_sha, inputs_sha256=inputs_sha, now=now_utc
    )
    if found is None:
        return ""
    outcome, old = found
    if outcome == "carried":
        said = (
            f"day reel {project} was re-rendered after your approval with the same plan "
            f"inputs (a re-encode): your approval carries over from {old} to {media_sha}"
        )
    else:
        said = (
            f"day reel {project} was re-rendered after your approval and its content "
            f"changed ({old} -> {media_sha}): approve the new render"
        )
    queue_time.record_alert(
        conn, queue_time.RERENDERED, project, said,
        cause="approval_carried" if outcome == "carried" else "approval", now=now_utc,
        replace=True,
    )  # fmt: skip
    return said


def _trip_country_or_none(lookup: Callable, request: DayReelRequest, link: str) -> Optional[str]:
    """The trip's country for the title card, or None (no flag): the flag is
    cosmetic, so a failed lookup is logged and never fails the render."""
    try:
        return lookup(link, request.recording_date)
    except Exception as exc:
        logger.warning("day reel country lookup failed for %s: %s", request.name, exc)
        return None


def _edited_words_problem(storage_path: Path, project: str) -> str:
    """Why this reel must not be re-rendered over the owner's edited words, or ""."""
    from .day_reel_words import edited_problem

    conn = open_queue_db(storage_path)
    try:
        return edited_problem(conn, project) or ""
    finally:
        conn.close()


def _refuse(ledger: Path, request: DayReelRequest, reason: str, **extra) -> Outcome:
    record = {"name": request.name, "state": "refused", "reason": reason}
    _write_json(ledger, {**record, "video_file_id": request.video_file_id, **extra})
    return Outcome(request.name, "refused", reason)


def _render_photo_reel(
    drive, request: DayReelRequest, incoming: Path, renderer=None, reuse_check=None
):
    """``(video, plan)``: the photo reel rendered from the plan the request pins, and
    nothing else. Raises ``ReelPlanError`` when the source keeps no plan, the plan is
    missing or changed since journal-day wrote it (its sha256), its quote is not the
    request's, or a still does not match; never re-plans to get past any of them.
    ``reuse_check(plan)`` true: the plan is checked as always but not rendered, and the
    video is None (an earlier pass's finished render stands)."""
    from ..pipeline.photos.reel_plan import (
        PLAN_NAME,
        ReelPlanError,
        load_plan,
        render_from_plan,
        sha256_file,
    )

    fetch = getattr(drive, "fetch_photo_reel", None)
    if fetch is None:
        raise ReelPlanError(
            f"{request.name} names a reel plan, but this source keeps none: a photo reel comes "
            "only from journal-day's local inbox, with the plan it wrote before the Approve"
        )
    incoming.mkdir(parents=True, exist_ok=True)
    folder = fetch(request.video_file_id, incoming)
    plan_path = Path(folder) / PLAN_NAME
    if not plan_path.is_file():
        raise ReelPlanError(f"{request.name}: no {PLAN_NAME} in {folder}")
    got = sha256_file(plan_path)
    if got != request.reel_plan_sha256:
        raise ReelPlanError(
            f"{request.name}: {PLAN_NAME} sha256 {got[:12]}... is not the "
            f"{request.reel_plan_sha256[:12]}... journal-day wrote: the plan changed after it"
        )
    plan = load_plan(plan_path)
    if plan["quote"] != request.quote_shown:
        raise ReelPlanError(
            f"{request.name}: the request's quote {request.quote_shown!r} is not the plan's "
            f"{plan['quote']!r}"
        )
    if reuse_check is not None and reuse_check(plan):
        return None, plan
    video = (renderer or render_from_plan)(plan_path, Path(folder), incoming / "photo-reel.mp4")
    return Path(video), plan


def _refuse_plan(ledger: Path, request: DayReelRequest, why: str, now_utc: str) -> Outcome:
    """Refuse a photo reel whose plan can't be rendered as written, and raise one
    health incident: after the Approve it is never re-planned, so a person must look."""
    reason = f"photo reel not rendered: {why}"
    outcome = _refuse(ledger, request, reason)
    _raise_plan_incident(request, why, now_utc)
    return Outcome(outcome.name, outcome.state, outcome.reason + "; health incident raised")


def _raise_plan_incident(request: DayReelRequest, why: str, now_utc: str) -> None:
    from ..health.store import (
        default_data_root,
        default_incidents_dir,
        new_incident,
        safe_name,
        write_row,
    )

    key = f"{PLAN_REFUSED_KIND}:{request.name}"
    detail = (
        f"Photo reel {request.name} (day {request.recording_date}) was refused: {why}. It "
        "renders only from the reel-plan.json journal-day wrote before the Approve and is never "
        "re-planned after it; run journal-day again for the day to make a new plan."
    )
    try:
        row = new_incident(
            PLAN_REFUSED_KIND,
            key,
            f"{PLAN_REFUSED_KIND}_{safe_name(request.name)}.json",
            now_utc,
            request=request.name,
            recording_date=request.recording_date,
            video_file_id=request.video_file_id,
            cause=why,
            detail=detail,
        )
        write_row(default_incidents_dir(default_data_root()), row)
    except OSError as exc:
        logger.warning("could not record the reel plan incident %s: %s", key, exc)


def _process_one(
    drive,
    request: DayReelRequest,
    *,
    ledger: Path,
    work: Path,
    storage_path: Path,
    now_utc: str,
    privacy: dict,
    renderer: Callable,
    location_check: Callable[[Path], bool],
    link: str,
    register_tracking: Callable = _default_register_tracking,
    country: Optional[str] = None,
    scheduled_at_utc: str,
    place_check: Optional[Callable[[Path, str], Tuple[str, str]]] = None,
    route: str = "",
    slot_note: str = "",
    slot_basis: Optional[dict] = None,
    photo_reel_renderer: Optional[Callable[[Path, Path, Path], Path]] = None,
    stills_place_check: Optional[Callable[[list, str], Tuple[str, str]]] = None,
    day_public: Optional[Callable[[str], bool]] = None,
    picture_steps: Optional[Callable[[Path, Path], Tuple[Path, dict]]] = None,
    gpx_dir: Optional[Path] = None,
    gazetteer: Optional[Path] = None,
    quote_county: Optional[Callable[[Optional[Path], list], str]] = None,
) -> Outcome:
    """One reel: download, place check, privacy render, queue at ``scheduled_at_utc``
    (its calendar slot: there is no "now" default). ``slot_note`` (how the slot was
    found, e.g. on an owner-stated photo post time) goes on the outcome line;
    ``slot_basis`` is recorded with the queued reel (``day_reel_gate.record_slot_basis``)
    so a late approval can move it when the spool shows no photo post (and, for a reel
    whose slot waits for its photo post, BEFORE the rows: a reel never sits queued at
    its placeholder time unmarked). ``day_public`` is asked at queue time
    (``enqueue_from_plan_sidecar``): a day not public records an alert at once.
    A render of a reel approved as another render is said at once
    (``day_reel_gate.rerendered``): the approval carries over when only the encode
    changed (same plan inputs, :func:`render_inputs_sha256`), else it is asked again.
    A phone clip is stabilised and graded (``picture_steps``, :func:`prepare_phone_clip`)
    between its place check and its privacy render; what they did is the evidence's
    ``picture``. Both fail open: a clip that can't be stabilised or graded here (an
    ffmpeg without lut3d) is rendered as it is, and the outcome line says why."""
    notes = [n for n in (route, slot_note) if n]
    picture = None
    # The work folder holds the plan sidecar the queued rows read, and the plan carries
    # the owner's own words, which a re-render would replace. An edited reel's folder is
    # left whole until the render is known to be reused (kept) or to be needed (refused).
    edited = _edited_words_problem(storage_path, f"day-reel-{request.video_file_id}")
    # A reel run again (held, or its day handed over again) with the plan and words it
    # was rendered from keeps its render: only a changed input renders it again.
    prior = _prior_render(work) if request.reel_plan_sha256 else None
    if work.exists() and not edited:
        if prior is None:
            shutil.rmtree(work)
        else:
            for child in work.iterdir():
                if child.name not in (RENDER_NAME, RENDER_INPUTS_NAME):
                    shutil.rmtree(child) if child.is_dir() else child.unlink()
    reused = None
    incoming = work / "incoming"
    output = work / RENDER_NAME
    mask = work / "privacy-mask.mkv"
    try:
        try:
            check_flag(country)  # before the download: a flag this host can't draw holds the reel
        except FlagUnavailableError as exc:
            return Outcome(request.name, "held", f"title card flag for {country}: {exc}")
        if request.reel_plan_sha256:
            from ..pipeline.photos.reel import ReelError
            from ..pipeline.photos.reel_plan import ReelPlanError

            placed: dict = {}

            def shown_for(plan):
                place_, note_ = (stills_place_check or checked_place_from_stills)(
                    [entry.get("gps") for entry in plan["stills"]], request.place
                )
                placed["place"], placed["note"] = place_, note_
                return _shown_text(request, link, place_, country)

            def reusable(plan):
                nonlocal reused
                if prior is not None and prior["key"] == _photo_render_key(
                    request, shown_for(plan), country
                ):
                    reused = prior
                return reused is not None

            try:
                source, plan = _render_photo_reel(
                    drive, request, incoming, photo_reel_renderer, reuse_check=reusable
                )
            except ReelPlanError as exc:
                return _refuse_plan(ledger, request, str(exc), now_utc)
            except ReelError as exc:  # the render itself failed: same plan, next hour
                return Outcome(request.name, "held", f"photo reel render failed: {exc}")
            stills_gps = [entry.get("gps") for entry in plan["stills"]]
            if "place" in placed:  # already asked for the reuse check
                place, place_note = placed["place"], placed["note"]
            else:
                place, place_note = (stills_place_check or checked_place_from_stills)(
                    stills_gps, request.place
                )
            fixes = _still_fixes(stills_gps)
            county = functools.partial(quote_county or clip_county, None, fixes)
        else:
            try:
                source = drive.download(request.video_file_id, incoming)
            except DriveReadError as exc:
                return Outcome(request.name, "held", str(exc))
            try:
                place, place_note = (
                    place_check or functools.partial(checked_place, gpx_dir=gpx_dir)
                )(source, request.place)
            except PlaceNotFoundError as exc:  # no GPS, no GPX: never a guessed county
                return _refuse(ledger, request, f"place not found, not rendered: {exc}")
            county = functools.partial(
                quote_county or functools.partial(clip_county, gpx_dir=gpx_dir), source, []
            )
        wrong_quote = quote_place_problems(request, county, gazetteer)
        if wrong_quote:  # the last gate: a quote naming a place outside the clip's county
            return _refuse(
                ledger, request, "quote refused, not rendered: " + "; ".join(wrong_quote)
            )
        missing = required_text_problems(
            title=title_card_text(request, link), place=place, flag=country is not None
        )  # the pre-render gate: before the stabilise, the privacy pass and the encode
        missing += reel_sights.sights_place_problems(request.sights, place=place)
        missing += reel_sights.time_word_problems(title_card_text(request, link), what="card")
        if request.shots:
            missing += reel_sights.card_shot_problems(
                title_card_text(request, link), request.shots, TITLE_CARD_SECONDS
            )
            missing += story_length_problems(request.shots[-1].end)
        if missing:
            return _refuse(ledger, request, "not rendered: " + "; ".join(missing))
        source_sha = reused["source_sha256"] if reused else _file_sha256(source)
        if request.preview_inputs_sha256 and not request.reel_plan_sha256:
            queued = reel_render_inputs_sha256(
                reel_render_inputs(request, link, source_sha, country)
            )
            if queued != request.preview_inputs_sha256:
                return _refuse(
                    ledger, request,
                    "not rendered: the reel differs from the one the owner previewed "
                    "(its video, title, place, flag or quote changed after the preview); "
                    "run journal-day again and approve the new preview",
                )  # fmt: skip
        if place_note:
            notes.append(place_note)
        if not request.reel_plan_sha256:
            try:
                source, picture = (picture_steps or prepare_phone_clip)(source, work / "picture")
            except Exception as exc:  # an enhancement: never holds or refuses the reel
                logger.warning("day reel %s: phone clip used as shot: %s", request.name, exc)
                picture = {"failed": str(exc)}
        try:
            shown = _shown_text(request, link, place, country)
            if reused:
                evidence = dict(reused["evidence"])
            else:
                if edited:  # a render would replace the owner's words: never started
                    return _refuse(ledger, request, edited)
                (work / RENDER_INPUTS_NAME).unlink(missing_ok=True)
                evidence = renderer(source, output, mask, **shown)
                if request.quote_shot:
                    evidence = {**evidence, "quote_shot": request.quote_shot}
                if request.reel_plan_sha256 and output.is_file():
                    _write_json(
                        work / RENDER_INPUTS_NAME,
                        {
                            "key": _photo_render_key(request, shown, country),
                            "source_sha256": source_sha,
                            "output_sha256": _file_sha256(output),
                            "evidence": evidence,
                        },
                    )
        except CpuRouteError as exc:  # the CPU route itself did not run: retried next hour
            return Outcome(request.name, "held", str(exc))
        except SubjectCoveredError as exc:  # never posted; the ledger says where it all went
            return _refuse(ledger, request, f"privacy render failed: {exc}", text_layout=exc.layout)
        except Exception as exc:  # any failed privacy pass refuses; nothing is queued
            return _refuse(ledger, request, f"privacy render failed: {exc}")
    finally:
        shutil.rmtree(incoming, ignore_errors=True)
        shutil.rmtree(work / "picture", ignore_errors=True)
        mask.unlink(missing_ok=True)
    if edited and reused:  # same inputs, same render: the sidecar and its words stand
        note = "kept: the owner's edited words stand and the render is unchanged"
        _write_json(ledger, {"name": request.name, "state": "kept", "note": note})
        return Outcome(request.name, "kept", note)
    if picture is not None:
        evidence = {**evidence, "picture": picture}

    if not output.is_file() or output.stat().st_size == 0:
        return _refuse(ledger, request, "privacy render produced no video")
    if not location_check(output):
        return _refuse(ledger, request, "location metadata is still present in the render")

    platforms, refusal = _short_platforms(request, fingerprint_media(output))
    if refusal:
        return _refuse(ledger, request, refusal)
    if evidence.get("place_note"):
        notes.append(evidence["place_note"])
    if audio_note(evidence):
        notes.append(audio_note(evidence))
    if picture_note(evidence):
        notes.append(picture_note(evidence))
    note = "; ".join(notes)
    if note:
        logger.warning("day reel %s: %s", request.name, note)
    # R15: the bio line is Instagram's alone; Facebook and YouTube get the words without it.
    plain = lead_with_sights(without_bio(request.caption), request.sights)
    doc = build_asset_sidecar(
        output,
        title=day_reel_title(
            reel_date_label(request.recording_date) or day_of(link),
            place,
            plain,
            request.recording_date,
            request.sights,
        ),
        description=youtube_description(plain, link),
        tags=youtube_tags(plain),
        recording_date=request.recording_date,
        platforms=platforms,
        required_platforms=platforms,
        scheduled_at_utc=scheduled_at_utc,
        project_name=f"day-reel-{request.video_file_id}",
        caption=reel_caption(lead_with_sights(request.caption, request.sights)),
        facebook_caption=plain,
        first_comment=journal_first_comment(platforms, link, request.recording_date),
        place_gate=False,  # its own place line and site text: required_text_problems
    )
    sidecar_path, _ = write_asset_bundle(work, doc, {"classes": privacy})
    receipt = {"request": request.name, "video_file_id": request.video_file_id}
    receipt.update(output_sha256=doc["shorts"][0]["media"]["sha256"], evidence=evidence)
    if place_note:  # what the place line shows instead of the request's, and why
        receipt.update(place_requested=request.place, place_shown=place, place_note=place_note)
    _write_json(work / "day_reel_receipt.json", {**receipt, "privacy_classes": privacy})
    verify_media(load_publish_plan(sidecar_path).shorts[0])
    project = doc["shorts"][0]["project_name"]
    media_sha = doc["shorts"][0]["media"]["sha256"]
    inputs_sha = render_inputs_sha256(
        source_sha=source_sha, shown=shown, request=request, link=link, platforms=platforms,
        burned=burned_labels(evidence),
    )  # fmt: skip
    conn = open_queue_db(storage_path)
    try:
        # Said at render time, never first at the slot: a render of a reel approved as
        # another one carries the approval (a re-encode) or asks for it again.
        rerender = _note_rerender(conn, project, media_sha, inputs_sha, now_utc)
        if rerender:
            note = f"{note}; {rerender}" if note else rerender
        if slot_basis and slot_basis.get("basis") == day_reel_gate.AWAITING_PHOTO_POST:
            # Before the rows: its placeholder slot is never taken as its slot.
            _record_basis(conn, project, slot_basis, now_utc)
        # The pipeline route: a reel queued ahead of its approval records a
        # queued_unapproved alert; a chat approval in the request is recorded with the rows.
        result = enqueue_from_plan_sidecar(
            conn,
            sidecar_path,
            route=queue_time.PIPELINE,
            approved_in_chat=request.approved_in_chat,
            day_public=day_public,
        )
        if slot_basis and slot_basis.get("unknown"):
            refused, paused = queue_time.refused_token(slot_basis.get("error")), None
            if refused is not None:  # Meta refused its token: pause Facebook, as every pass
                paused = pause_for_auth(conn, "facebook", refused)
                conn.commit()
            queue_time.photo_post_unknown(
                conn, project, slot_basis["unknown"], now=now_utc,
                short_index=doc["shorts"][0]["short_index"], paused=paused,
            )  # fmt: skip
    except DeliveryPlanConflictError as exc:
        if rerender:  # the queued rows read this very sidecar: said, not refused
            _write_json(ledger, {"name": request.name, "state": "rerendered", "note": rerender})
            return Outcome(request.name, "rerendered", rerender)
        return _refuse(ledger, request, f"queue refused the reel: {exc}")
    except (PublishPlanSidecarError, ValueError, sqlite3.Error) as exc:
        # Recorded so this one request is not retried every hour, and never
        # stops the requests after it in the folder.
        return _refuse(ledger, request, f"queue refused the reel: {exc}")
    finally:
        conn.close()
    if result.refused and not (result.enqueued or result.already_present):
        # Refused at enqueue (the final-text review, or the same content already
        # queued under another name): recorded, never reported as enqueued.
        return _refuse(ledger, request, f"queue refused the reel: {result.refused[0][2]}")
    delivery_ids = tuple(int(entry[3]) for entry in result.enqueued)
    present = result.already_present_count
    if slot_basis and slot_basis.get("photo_live_at"):
        basis_note = _record_slot_basis_safely(storage_path, project, slot_basis, now_utc)
        if basis_note:
            note = f"{note}; {basis_note}" if note else basis_note
    tracking_note = _register_tracking_safely(
        register_tracking, doc["shorts"][0]["project_name"], doc["shorts"][0]
    )
    if tracking_note:
        note = f"{note}; {tracking_note}" if note else tracking_note
    record = {"name": request.name, "state": "enqueued", "sidecar": str(sidecar_path)}
    record.update(video_file_id=request.video_file_id, delivery_ids=list(delivery_ids))
    record.update(platforms=list(platforms), scheduled_at=scheduled_at_utc)
    _write_json(ledger, record)
    sources = {c.approval_source for c in result.checks}
    approval = (
        f"; approved ({next(iter(sources))}: {request.approved_in_chat})"
        if request.approved_in_chat and sources == {"chat"}
        else f"; approved ({next(iter(sources))})"
        if sources and None not in sources
        else "; waiting for your approval on the Approve page (alert recorded)"
    )
    for check in result.checks:
        if check.day_not_public:  # recorded as an alert now, never found first at the slot
            note = f"{note}; {check.day_not_public}" if note else check.day_not_public
    waits = bool(slot_basis) and slot_basis.get("basis") == day_reel_gate.AWAITING_PHOTO_POST
    when = "a slot booked once the day's photo post is live" if waits else scheduled_at_utc
    reason = (
        f"{len(delivery_ids)} new, {present} already queued ({', '.join(platforms)}) "
        f"for {when}{approval}"
    )
    return Outcome(request.name, "enqueued", reason + (f"; {note}" if note else ""), delivery_ids)


#: A standalone phone reel's receipt, beside its render (:func:`render_standalone_clip`).
STANDALONE_RECEIPT_SCHEMA = "gms.standalone_reel_receipt/v1"


class StandaloneRenderError(RuntimeError):
    """A standalone phone reel was not rendered; the message says why in plain words."""


def _standalone_picture(picture_steps, source: Path, work: Path) -> Tuple[Path, dict]:
    """The clip stabilised and graded (:func:`prepare_phone_clip`), or as it is and why."""
    try:
        return (picture_steps or prepare_phone_clip)(source, work / "picture")
    except Exception as exc:  # an enhancement: never holds or refuses the reel
        logger.warning("standalone reel %s: phone clip used as shot: %s", source.name, exc)
        return source, {"failed": str(exc)}


def _check_standalone_text(title: str, country: Optional[str], quote: str) -> None:
    """Refuse, before any render, a title card or quote a day reel request would refuse:
    over the length, unreadable in the safe zone, or a quote too long to wrap; and a
    flag asked for without a title card to carry it."""
    if country and not title:
        raise StandaloneRenderError("a flag needs a title card to sit over: pass --title")
    try:
        if title:
            if len(title) > MAX_TITLE_CARD_CHARS:
                raise ValueError(f"title card is over {MAX_TITLE_CARD_CHARS} characters")
            sights_card_lines(title)  # the layout the queue-time burn uses: one line or two
            check_flag(country)
        if quote:
            if len(quote) > MAX_QUOTE_CHARS:
                raise ValueError(f"quote is over {MAX_QUOTE_CHARS} characters")
            quote_lines(quote)
    except (ValueError, FlagUnavailableError) as exc:
        raise StandaloneRenderError(str(exc)) from exc


_SPEAKER_TAIL = re.compile(r"\s+[-\u2013\u2014]\s+[^-\u2013\u2014]+$")


def _check_standalone_quote(
    quote: str,
    quote_source: Union[str, dict],
    quote_fetch: Optional[Callable[[str], bytes]],
    quote_shot: str,
    shots: Optional[Sequence["reel_sights.Shot"]],
    recorded: Optional[dict] = None,
) -> Tuple[Optional[float], Optional[dict]]:
    """``(quote_at, verification)`` for a standalone quote, refused before any render:
    the words (without the ``- Name`` speaker) must stand word for word on
    ``quote_source`` (:func:`reel_quote.verify`), and ``quote_shot`` must be one of
    ``shots`` (:func:`reel_sights.quote_start_for`, as the queue-time step times it).
    ``recorded`` is a verification already made of this reel's quote at this source
    (:func:`_recorded_verification`): it is reused, the page never fetched again."""
    if quote_shot and not quote:
        raise StandaloneRenderError("--quote-shot needs --quote: there is no quote to time")
    if quote_shot and not shots:
        raise StandaloneRenderError("--quote-shot needs --shots: a shots.json to time it by")
    if not quote:
        return None, None
    if not quote_source:
        raise StandaloneRenderError(
            "a quote needs --quote-source: a page carrying the exact words (a lyric host "
            "such as letras.com, genius.com or azlyrics.com counts)"
        )
    if isinstance(quote_source, dict):  # a request's source record, checked again here
        found = reel_quote.problems(_SPEAKER_TAIL.sub("", quote), quote_source)
        if found:
            raise StandaloneRenderError("quote not verified: " + "; ".join(found))
        verification = quote_source.get("verified")
        return _quote_shot_start(quote_shot, shots), verification
    if recorded and recorded.get("url") == quote_source:  # verified for this reel already
        return _quote_shot_start(quote_shot, shots), recorded
    try:
        verification = reel_quote.verify(
            _SPEAKER_TAIL.sub("", quote), quote_source, get=quote_fetch
        )
    except ValueError as exc:
        raise StandaloneRenderError(
            f"quote not verified: {exc}; --quote-source must be a page carrying the exact "
            "words (lyric hosts such as letras.com, genius.com, azlyrics.com count)"
        ) from exc
    return _quote_shot_start(quote_shot, shots), verification


def _quote_shot_start(
    quote_shot: str, shots: Optional[Sequence["reel_sights.Shot"]]
) -> Optional[float]:
    """When the quote starts centred in ``quote_shot``, or ``None`` with no shot named."""
    if not quote_shot:
        return None
    try:
        at = reel_sights.quote_start_for(
            quote_shot, shots, card_seconds=TITLE_CARD_SECONDS, gap=QUOTE_GAP_SECONDS,
            seconds=QUOTE_SECONDS,
        )  # fmt: skip
    except ValueError as exc:
        raise StandaloneRenderError(str(exc)) from exc
    return at


def _recorded_verification(out_dir: Path, quote: str, quote_source: str) -> Optional[dict]:
    """The verification this reel's own receipt (``<out_dir>/short_01.receipt.json``, left by
    an earlier render) holds for this quote at this source, ``None`` when it holds none:
    a source verified once for a reel is reused, never fetched again."""
    try:
        receipt = json.loads(
            (out_dir / f"{Path(RENDER_NAME).stem}.receipt.json").read_text("utf-8")
        )
        found = receipt["quote_verification"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if (
        isinstance(receipt, dict)
        and isinstance(found, dict)
        and receipt.get("quote") == quote
        and found.get("url") == quote_source
    ):
        return found
    return None


def _clip_seconds(source: Path) -> float:
    from .media_fingerprint import _probe_video

    return float(_probe_video(Path(source), timeout=60)[0])


@dataclass
class StandalonePreflight:
    """Every refusal :func:`render_standalone_clip` would make, found without rendering,
    writing or (for a source already verified) fetching; and what the checks learned."""

    faults: "list[refusals.Fault]" = field(default_factory=list)
    quote_at: Optional[float] = None
    quote_verification: Optional[dict] = None
    shown_place: str = ""
    place_note: str = ""

    @property
    def ready(self) -> bool:
        return not self.faults


def standalone_preflight(
    source: Path,
    out_dir: Optional[Path] = None,
    *,
    place: str = "",
    title: str = "",
    country: Optional[str] = None,
    quote: str = "",
    quote_source: Union[str, dict] = "",
    quote_fetch: Optional[Callable[[str], bytes]] = None,
    quote_shot: str = "",
    shots: Optional[Sequence["reel_sights.Shot"]] = None,
    platforms: Sequence[str] = (),
    place_check: Optional[Callable[[Path, str], Tuple[str, str]]] = None,
    duration_of: Optional[Callable[[Path], float]] = None,
) -> StandalonePreflight:
    """The one list of refusals for a standalone reel, every check run (none stops the
    rest): the clip, the title card and flag, the quote and its source, the place, and
    each of ``platforms``' length limit (:mod:`platform_limits`, on the clip's own length:
    the title card and quote are overlays). :func:`render_standalone_clip` runs it first
    and refuses once with all of it; ``day-reels render-clip --check`` prints it and stops.
    No render, no file written. A quote source is fetched only when this reel's receipt
    (``out_dir``) or the request's own record (a dict) does not already verify it."""
    source = Path(source)
    result = StandalonePreflight()
    add = result.faults.append
    clip_ok = source.is_file()
    if not clip_ok:
        add(refusals.Fault(f"no clip at {source}", "pass --source <the phone clip>"))
    title, quote = " ".join((title or "").split()), " ".join((quote or "").split())
    try:
        _check_standalone_text(title, country, quote)
    except StandaloneRenderError as exc:
        add(
            refusals.Fault(
                str(exc), "change --title, --country or --quote until a day reel would take them"
            )
        )
    recorded = (
        _recorded_verification(Path(out_dir), quote, quote_source)
        if out_dir and quote and isinstance(quote_source, str) and quote_source
        else None
    )
    try:
        result.quote_at, result.quote_verification = _check_standalone_quote(
            quote, quote_source, quote_fetch, quote_shot, shots, recorded
        )
    except StandaloneRenderError as exc:
        add(refusals.Fault(
            str(exc),
            "give --quote-source a page the pipeline can read that carries the exact words "
            "(or reuse a request's verified source record); --quote-shot needs --quote and --shots",
        ))  # fmt: skip
    if not clip_ok:
        return result
    try:
        shown, note = (place_check or checked_place)(source, place)
    except Exception as exc:  # noqa: BLE001 -- any failure to place the clip is a fault, not a crash
        add(refusals.Fault(
            f"no place: {exc}",
            "shoot with GPS on, or set photos.gpx_dir to the day's GPX folder so the clip can be placed",
        ))  # fmt: skip
    else:
        result.shown_place, result.place_note = shown, note
        if not shown:
            add(refusals.Fault(
                "no place line (no county was found to show)",
                "use a clip with a GPS fix inside a county the geocoder knows",
            ))  # fmt: skip
    if platforms:
        try:
            seconds = (duration_of or _clip_seconds)(source)
        except Exception as exc:  # noqa: BLE001 -- an unreadable clip is a fault
            add(refusals.Fault(f"the clip could not be measured: {exc}", "pass a readable video"))
        else:
            for platform in platforms:
                kind = platform_limits.DELIVERY_KIND.get(platform, "")
                over = platform_limits.violations(platform, kind, duration_s=seconds, size_bytes=0)
                for line in over:
                    add(refusals.Fault(
                        line, "trim the clip to fit, or leave that platform out",
                        kind=refusals.LIMIT,
                    ))  # fmt: skip
    return result


def render_standalone_clip(
    source: Path,
    out_dir: Path,
    *,
    place: str = "",
    title: str = "",
    country: Optional[str] = None,
    quote: str = "",
    as_shot: bool = False,
    quote_source: Union[str, dict] = "",
    quote_fetch: Optional[Callable[[str], bytes]] = None,
    quote_shot: str = "",
    shots: Optional[Sequence["reel_sights.Shot"]] = None,
    quote_at: Optional[float] = None,
    privacy_reporter: Callable = _default_privacy_reporter,
    renderer: Callable = _default_renderer,
    cpu_renderer: Optional[Callable] = None,
    gpu_lock: Callable = shared_gpu_lock,
    location_check: Callable[[Path], bool] = _default_location_check,
    place_check: Optional[Callable[[Path, str], Tuple[str, str]]] = None,
    picture_steps: Optional[Callable[[Path, Path], Tuple[Path, dict]]] = None,
    platforms: Sequence[str] = (),
    duration_of: Optional[Callable[[Path], float]] = None,
) -> dict:
    """One phone clip made into a standalone reel (no journal day, no Day N card),
    the same way a day reel's clip is: place checked on the clip's own GPS
    (:func:`checked_place`, the county when none is named), stabilised and graded
    (:func:`prepare_phone_clip`, failing open: a clip that can't be is used as
    shot and the receipt's ``notes`` say why), rendered with the site and sound fix
    burned over it (``renderer``; on the CPU while a backlog render holds the GPU; blur
    is disabled by owner 2026-12-05, so nothing is masked or held for privacy),
    location metadata checked gone, and vertical within a Short's length.

    ``title`` opens the reel as its title card, with ``country``'s flag over it
    (a day reel's card and flag, any words); ``quote`` fades in after it, its
    speaker written into it (``"... - Name"``). Both are checked as a day reel
    request's are (one line; a title the safe zone can read; a quote that wraps
    to at most five lines) before anything is rendered. ``quote_at`` is when the quote
    starts (a mixed reel's quote over its shot). ``as_shot`` skips the
    stabilise and grade for a clip the owner has already stabilised and enhanced.

    A quote must stand word for word on ``quote_source`` (a page; ``quote_fetch``
    fetches it, for tests), recorded as the receipt's ``quote_verification``; a day
    reel request's source record (a dict) is checked with :func:`reel_quote.problems`
    instead, without fetching the page again. With
    ``quote_shot`` (a label in ``shots``) the quote starts centred in that shot, as
    the queue-time step times it; the receipt's ``quote_window`` is when it shows.

    Writes ``<out_dir>/short_01.mp4`` and ``<out_dir>/short_01.receipt.json``, whose
    ``privacy`` block is what ``gomoveshift enqueue-asset --receipt`` reads, so the
    reel is queued through that reviewed door after the owner has watched it.
    Nothing is queued here. Every refusal that can be known up front
    (:func:`standalone_preflight`: the clip, text, quote and its source, the place, each of
    ``platforms``' length limit) is checked before any work; a failing run raises one
    :class:`StandaloneRenderError` listing all of them with the fix for each, with no
    render left behind."""
    source, out_dir = Path(source), Path(out_dir)
    title, quote = " ".join((title or "").split()), " ".join((quote or "").split())
    found = standalone_preflight(
        source, out_dir, place=place, title=title, country=country, quote=quote,
        quote_source=quote_source, quote_fetch=quote_fetch, quote_shot=quote_shot,
        shots=shots, platforms=platforms, place_check=place_check, duration_of=duration_of,
    )  # fmt: skip
    if found.faults:
        raise StandaloneRenderError(refusals.summary(found.faults))
    quote_verification = found.quote_verification
    if quote_at is None:  # an explicit start (the journal preview's) wins over the shot's
        quote_at = found.quote_at
    privacy = privacy_reporter()  # recorded only: blur is disabled by owner 2026-12-05
    out_dir.mkdir(parents=True, exist_ok=True)
    output = out_dir / RENDER_NAME
    receipt_path = out_dir / f"{output.stem}.receipt.json"
    for stale in (output, receipt_path):
        stale.unlink(missing_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".standalone-", dir=out_dir))
    mask = work / "privacy-mask.mkv"
    try:
        shown_place, place_note = found.shown_place, found.place_note
        source_sha = _file_sha256(source)
        if as_shot:  # the owner stabilised and enhanced it already: never twice
            prepared, picture = source, {"skipped": "as shot: already stabilised and enhanced"}
        else:
            prepared, picture = _standalone_picture(picture_steps, source, work)
        shown = {"place": shown_place} if shown_place else {}
        if title:
            shown.update(title=title, country=country)
        if quote:
            shown["quote"] = quote
            if quote_at is not None:
                shown["quote_at"] = quote_at
        route = "gpu"
        try:
            try:
                with gpu_lock():
                    evidence = renderer(prepared, output, mask, **shown)
            except GpuLockBusyError:
                route = "cpu"
                evidence = (cpu_renderer or render_on_cpu)(prepared, output, mask, **shown)
        except Exception as exc:
            raise StandaloneRenderError(f"privacy render failed: {exc}") from exc
        if not output.is_file() or output.stat().st_size == 0:
            raise StandaloneRenderError("privacy render produced no video")
        if not location_check(output):
            raise StandaloneRenderError("location metadata is still present in the render")
        media = fingerprint_media(output)
        if media.width > media.height:
            raise StandaloneRenderError("landscape render: a reel must be vertical for Shorts")
        if media.duration_seconds > MAX_SHORT_SECONDS:
            raise StandaloneRenderError(
                f"{media.duration_seconds:.0f} s is over a Short's {MAX_SHORT_SECONDS:.0f} s"
            )
        evidence = {**evidence, "picture": picture}
        notes = [
            n
            for n in (
                place_note,
                evidence.get("place_note"),
                audio_note(evidence),
                picture_note(evidence),
            )
            if n
        ]
        receipt = {
            "schema": STANDALONE_RECEIPT_SCHEMA,
            "source_name": source.name,
            "source_sha256": source_sha,
            "output_sha256": _file_sha256(output),
            "route": route,
            "place_requested": place,
            "place_shown": shown_place,
            "title_card": title,
            "country": country or "",
            "quote": quote,
            "notes": notes,
            "evidence": evidence,
            "privacy": {"classes": privacy},
        }
        if quote_verification:
            receipt["quote_verification"] = quote_verification
        if quote_at is not None:
            receipt["quote_shot"] = quote_shot
            receipt["quote_window"] = list(quote_window(at=quote_at))
        _write_json(receipt_path, receipt)
        return receipt
    except BaseException:
        output.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
