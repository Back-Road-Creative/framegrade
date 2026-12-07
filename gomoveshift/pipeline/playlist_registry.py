"""Trip and county YouTube playlists, derived from data, never typed in.

The second and third playlist layers beside the country/format playlist that
``playlist_resolver`` picks (owner, 2026-12-06: "one for each Ireland trip ...
one for each county ... all three"):

- **trip**: one playlist per journey on the site (``content/journeys/*.md``).
  Its title comes from the journey's own dates, e.g.
  ``"Ireland Road Trip – Nov–Dec 2026"``; a trip that runs on renames its
  playlist, it never forks a second one. Every format but superlong parts and
  the mountains cam goes in it.
- **county**: one playlist per Irish county once the channel has
  ``county_min_long_forms`` public long-forms from it, holding every video
  from that county across all trips.

A registry playlist is found by the key stamped in its description
(:data:`KEY_PREFIX`), never by title, so a derived title can change without
losing the playlist. :func:`ensure_playlist` is the ONE function that creates
or renames one.

Trip evidence, strongest first, each refusing rather than guessing:

1. the video id is listed under a day of exactly one journey;
2. its recording date (YouTube ``recordingDetails``, which the uploader
   sets from the measured filmed-on day) falls inside exactly one journey's
   trip range, and the journey's country (when known) is the video's country.
   Two journeys match -> :class:`AmbiguousTripError`; a contradicting country
   -> :class:`TripCountryMismatchError`;
3. a USA video dated outside every trip is a home drive (``no trip``); an
   Irish video dated outside every trip, or any video with no date, is
   unresolved and filed in no trip playlist.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from .region_resolver import _BARE_AMBIGUOUS_COUNTIES, _IRISH_COUNTIES, derive_region

logger = logging.getLogger(__name__)

#: Stamped as the last line of every registry playlist's description; the
#: playlist's identity. ``trip/<journey slug>`` or ``county/<county>``.
KEY_PREFIX = "gomoveshift-playlist-key:"
_KEY_RE = re.compile(re.escape(KEY_PREFIX) + r"\s*((?:trip|county)/[a-z0-9-]+)")

#: Formats never filed in a trip or county playlist.
EXCLUDED_FORMATS = frozenset({"superlong", "stream"})

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_EN_DASH = "–"
_COUNTY_FORM_RE = re.compile(r"\bCounty\s+([A-Z][a-z]+)\b")
_BARE_COUNTY_RE = re.compile(
    r"\b(%s)\b" % "|".join(c.title() for c in sorted(_IRISH_COUNTIES - _BARE_AMBIGUOUS_COUNTIES))
)


class AmbiguousTripError(ValueError):
    """Two or more journeys claim the video; never guessed between."""


class TripCountryMismatchError(ValueError):
    """The recording date names a trip in another country than the video's."""


@dataclass(frozen=True)
class Trip:
    slug: str
    start: date
    end: date
    name: str
    country: Optional[str]  # "ireland"/"usa"/... or None when the journey doesn't say
    video_ids: frozenset[str] = frozenset()

    @property
    def key(self) -> str:
        return f"trip/{self.slug}"


@dataclass(frozen=True)
class TripVerdict:
    slug: Optional[str]  # None: no trip playlist
    reason: str  # "journey-listed" | "recording-date" | "home-drive" | "unresolved: ..."

    @property
    def resolved(self) -> bool:
        return self.slug is not None or self.reason == "home-drive"


# ----------------------------------------------------------------- trips


def _as_date(value: Any) -> Optional[date]:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def _name_from(doc: Mapping[str, Any], slug: str) -> str:
    trip = doc.get("trip") or {}
    explicit = str(trip.get("playlist_name") or "").strip()
    if explicit:
        return explicit
    title = str(doc.get("title") or "").strip()
    head = re.split(r"\s+[—–-]\s+|:", title, maxsplit=1)[0].strip()
    if head:
        return head
    return " ".join(w.title() for w in re.split(r"-", slug) if not w.isdigit())


def _country_from(doc: Mapping[str, Any], name: str) -> Optional[str]:
    trip = doc.get("trip") or {}
    explicit = str(trip.get("country") or doc.get("country") or "").strip()
    region = derive_region(explicit or name)
    return region if region in ("ireland", "usa") else None


def load_trips(site_path: Optional[Path]) -> list[Trip]:
    """Every journey with a usable trip range, sorted by start date. A missing
    site tree is an empty list (the caller reports it); an unreadable journey
    is skipped with a warning."""
    if not site_path:
        return []
    journeys = Path(site_path) / "content" / "journeys"
    if not journeys.is_dir():
        return []
    from .journal_publisher import load_journey

    trips: list[Trip] = []
    for path in sorted(journeys.glob("*.md")):
        if path.stem == "_index":
            continue
        try:
            doc, _ = load_journey(path)
        except (OSError, ValueError) as exc:
            logger.warning("playlist registry: journey %s unreadable (%s); skipped", path, exc)
            continue
        if doc.get("draft"):
            continue
        trip = doc.get("trip") or {}
        start, end = _as_date(trip.get("start_date")), _as_date(trip.get("end_date"))
        if start and not end and doc.get("live_journal") and not doc.get("finished"):
            # A trip still being journalled has no end date yet; it runs for the
            # journal_days the phone app accepts.
            try:
                days = int(trip.get("journal_days") or 0)
            except (TypeError, ValueError):
                days = 0
            end = start + timedelta(days=days - 1) if days > 0 else None
        if not start or not end or end < start:
            continue
        ids = {
            str(v.get("youtube_id"))
            for day in doc.get("days") or []
            for v in (day.get("videos") or [])
            if isinstance(v, Mapping) and v.get("youtube_id")
        }
        name = _name_from(doc, path.stem)
        trips.append(Trip(path.stem, start, end, name, _country_from(doc, name), frozenset(ids)))
    return sorted(trips, key=lambda t: (t.start, t.slug))


def site_path_from(config: Any = None) -> Optional[Path]:
    """``playlist_reconciler.site_path`` when set, else ``GMS_SITE_PATH``."""
    configured = getattr(getattr(config, "playlist_reconciler", config), "site_path", "") or ""
    raw = configured or os.environ.get("GMS_SITE_PATH", "")
    return Path(raw) if raw else None


# ----------------------------------------------------------------- titles


def month_span(start: date, end: date) -> str:
    """``Sep 2025`` / ``Nov–Dec 2026`` / ``Dec 2024–Jan 2025``."""
    a, b = _MONTHS[start.month - 1], _MONTHS[end.month - 1]
    if (start.year, start.month) == (end.year, end.month):
        return f"{a} {start.year}"
    if start.year == end.year:
        return f"{a}{_EN_DASH}{b} {start.year}"
    return f"{a} {start.year}{_EN_DASH}{b} {end.year}"


def trip_title(trip: Trip) -> str:
    """``<name> Road Trip – <months>``; a journey already named "... Road Trip" keeps
    its own words instead of reading "Road Trip Road Trip"."""
    name = trip.name.strip()
    if not name.lower().endswith("road trip"):
        name = f"{name} Road Trip"
    return f"{name} {_EN_DASH} {month_span(trip.start, trip.end)}"


def county_title(county: str) -> str:
    return f"County {county.title()}"


def _description(body: str, key: str) -> str:
    return f"{body}\n\n{KEY_PREFIX} {key}"


def trip_description(trip: Trip, site_url: str = "") -> str:
    body = (
        f"Every video from our {trip.name} road trip, "
        f"{month_span(trip.start, trip.end)}, in the order we filmed it."
    )
    if site_url:
        body += f"\nThe full journal: {site_url.rstrip('/')}/journeys/{trip.slug}/"
    return _description(body, trip.key)


def county_description(county: str) -> str:
    return _description(
        f"Every drive we've filmed in {county_title(county)}, Ireland, across all our trips.",
        f"county/{county.lower()}",
    )


def key_of(description: str) -> Optional[str]:
    match = _KEY_RE.search(description or "")
    return match.group(1) if match else None


# ----------------------------------------------------------------- facts


def irish_counties_in(texts: Iterable[str]) -> list[str]:
    """Distinct Irish counties named in ``texts`` (``County X`` anywhere, or a
    bare unambiguous county name), lowercase, in first-seen order, at most two
    (a drive that crosses a border is in both; more is a list, not a place)."""
    found: list[str] = []
    for text in texts:
        if not text:
            continue
        hits = [m.group(1).lower() for m in _COUNTY_FORM_RE.finditer(text)]
        hits += [m.group(1).lower() for m in _BARE_COUNTY_RE.finditer(text)]
        for county in hits:
            if county in _IRISH_COUNTIES and county not in found:
                found.append(county)
    return found if len(found) <= 2 else []


def trip_verdict(
    video_id: Optional[str],
    recording_date: Optional[str],
    region: Optional[str],
    trips: Sequence[Trip],
    *,
    published_at: Optional[str] = None,
) -> TripVerdict:
    """Which trip playlist a video belongs in -- see the module docstring.
    Raises on two journeys or a contradicting country; never guesses."""
    if video_id:
        listed = [t for t in trips if video_id in t.video_ids]
        if len(listed) > 1:
            raise AmbiguousTripError(
                f"{video_id} is listed in {len(listed)} journeys "
                f"({', '.join(t.slug for t in listed)})"
            )
        if listed:
            return TripVerdict(listed[0].slug, "journey-listed")
    day = _as_date(recording_date)
    if day is None:
        return TripVerdict(None, "unresolved: no recording date")
    published = _as_date(published_at)
    if published and day > published:
        return TripVerdict(None, f"unresolved: recording date {day} is after publishing")
    dated = [t for t in trips if t.start <= day <= t.end]
    if len(dated) > 1:
        raise AmbiguousTripError(
            f"recording date {day} falls in {len(dated)} trips ({', '.join(t.slug for t in dated)})"
        )
    if dated:
        trip = dated[0]
        if trip.country and region and trip.country != region:
            raise TripCountryMismatchError(
                f"recording date {day} is in trip {trip.slug} ({trip.country}) "
                f"but the video is from {region}"
            )
        return TripVerdict(trip.slug, "recording-date")
    if region == "usa":
        return TripVerdict(None, "home-drive")
    return TripVerdict(None, f"unresolved: {day} is in no trip ({region or 'no country'})")


# ----------------------------------------------------------------- apply


def list_registry_playlists(service) -> dict[str, dict]:
    """``{key: {"id", "title", "description"}}`` for every registry playlist on
    the channel, via one paginated ``playlists.list(mine=True)``. Two playlists
    carrying one key is refused: the registry never picks between them."""
    found: dict[str, dict] = {}
    token = None
    while True:
        resp = (
            service.playlists()
            .list(part="snippet", mine=True, maxResults=50, pageToken=token)
            .execute()
        )
        for item in resp.get("items", []) or []:
            snippet = item.get("snippet") or {}
            key = key_of(snippet.get("description", ""))
            if not key:
                continue
            if key in found:
                raise RuntimeError(f"two playlists carry registry key {key}: refusing to pick")
            found[key] = {
                "id": item.get("id"),
                "title": snippet.get("title", ""),
                "description": snippet.get("description", ""),
            }
        token = resp.get("nextPageToken")
        if not token:
            return found


def ensure_playlist(
    service, existing: dict[str, dict], key: str, title: str, description: str
) -> str:
    """The id of the registry playlist ``key``: renamed when its derived title
    changed (a trip that ran into a new month), created public when absent.
    The ONLY function that creates or renames a registry playlist. ``existing``
    is :func:`list_registry_playlists`' map, updated in place."""
    have = existing.get(key)
    if have:
        if have["title"] != title or have["description"] != description:
            service.playlists().update(
                part="snippet",
                body={"id": have["id"], "snippet": {"title": title, "description": description}},
            ).execute()
            logger.info("playlist registry: %s now titled %r", key, title)
            have.update(title=title, description=description)
        return have["id"]
    resp = (
        service.playlists()
        .insert(
            part="snippet,status",
            body={
                "snippet": {"title": title, "description": description},
                "status": {"privacyStatus": "public"},
            },
        )
        .execute()
    )
    pid = resp.get("id")
    if not isinstance(pid, str):
        raise RuntimeError(f"playlists.insert returned no id: {resp!r}")
    existing[key] = {"id": pid, "title": title, "description": description}
    logger.info("playlist registry: created %r (%s)", title, key)
    return pid


def is_member(service, playlist_id: str, video_id: str) -> bool:
    resp = (
        service.playlistItems().list(part="id", playlistId=playlist_id, videoId=video_id).execute()
    )
    return bool(resp.get("items"))


def insert_item(service, playlist_id: str, video_id: str) -> None:
    service.playlistItems().insert(
        part="snippet",
        body={
            "snippet": {
                "playlistId": playlist_id,
                "resourceId": {"kind": "youtube#video", "videoId": video_id},
            }
        },
    ).execute()


# ----------------------------------------------------------- upload time


def enabled(config: Any) -> bool:
    # ``is True``: a mocked config (MagicMock attribute) never turns the layer on.
    return getattr(getattr(config, "playlist_reconciler", None), "registry_enabled", False) is True


def _metadata_region(metadata: Mapping[str, Any]) -> str:
    region = str(metadata.get("region") or "").strip().lower()
    return region or derive_region(metadata.get("location"), metadata.get("resolved_location"))


def _metadata_format(metadata: Mapping[str, Any]) -> str:
    return str(metadata.get("format") or "").strip().lower()


def preflight(metadata: Mapping[str, Any], config: Any) -> TripVerdict:
    """Before ``videos.insert``: the video's trip verdict. Raises
    :class:`AmbiguousTripError` / :class:`TripCountryMismatchError` so a
    contradiction is fixed in the journey before anything goes public. A no-op
    verdict while the registry is off."""
    if not enabled(config):
        return TripVerdict(None, "registry off")
    trips = load_trips(site_path_from(config))
    return trip_verdict(
        None, metadata.get("recording_date"), _metadata_region(metadata) or None, trips
    )


def file_upload(service, video_id: str, metadata: Mapping[str, Any], config: Any) -> list[str]:
    """After the country/format playlist: file ``video_id`` in its trip playlist
    (created or renamed as needed) and in its county playlists that already
    exist (the nightly reconciler creates a county playlist once it reaches its
    threshold). Returns the playlist ids it is now in. Off unless enabled."""
    if not enabled(config) or _metadata_format(metadata) in EXCLUDED_FORMATS:
        return []
    region = _metadata_region(metadata) or None
    trips = load_trips(site_path_from(config))
    verdict = trip_verdict(None, metadata.get("recording_date"), region, trips)
    existing = list_registry_playlists(service)
    site_url = getattr(getattr(config, "drive", None), "site_url", "") or ""
    targets: list[str] = []
    if verdict.slug:
        trip = next(t for t in trips if t.slug == verdict.slug)
        targets.append(
            ensure_playlist(
                service, existing, trip.key, trip_title(trip), trip_description(trip, site_url)
            )
        )
    if region == "ireland":
        texts = [str(metadata.get("location") or ""), *map(str, metadata.get("places") or [])]
        for county in irish_counties_in(texts):
            have = existing.get(f"county/{county}")
            if have:
                targets.append(have["id"])
    for pid in targets:
        if not is_member(service, pid, video_id):
            insert_item(service, pid, video_id)
    if verdict.slug is None:
        logger.info("playlist registry: %s in no trip playlist (%s)", video_id, verdict.reason)
    return targets
