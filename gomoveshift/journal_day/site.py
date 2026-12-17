"""Signed client for the site's journal API (the same calls the phone app makes).

Signing matches ``svc-media-bridge/approval-app/JournalServer.gs``:
``hex(HMAC-SHA256(secret, method + "\\n" + path + "\\n" + ts + "\\n" + body))`` in
``X-Journal-Sig``, the unix time in ``X-Journal-Ts``. The secret comes from the
``GMS_JOURNAL_SECRET`` environment variable and is never logged.

``fetch_trips`` reads the site's public ``/journal-trips.json`` (no signing) and
``resolve_trip_day`` turns it and the photos' capture dates into the journey
slug and day number, so neither is ever hardcoded.

Every request names its agent (``site_http.site_headers``): the site answers HTTP 403
to Python's default agents.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image

from ..site_http import site_headers

MAX_BASE64 = 1_400_000
MAX_PHOTOS = 10
KEY = re.compile(r"^[0-9a-f]{16}$")
SLUG = re.compile(r"^[a-z0-9-]{1,60}$")
HASHTAG = re.compile(r"^#[A-Za-z0-9]{1,40}$")
MAX_TRIPS_BYTES = 256 * 1024
MAX_ALT = 200


class JournalError(RuntimeError):
    pass


def sign(secret: str, method: str, path: str, ts: str, body: str) -> str:
    msg = f"{method}\n{path}\n{ts}\n{body}".encode()
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def photo_b64(path: Path) -> str:
    """The photo as base64 JPEG under the server's limit (shrunk if needed)."""
    data = path.read_bytes()
    encoded = base64.b64encode(data).decode()
    im = None
    dim, quality = 2048, 85
    while len(encoded) > MAX_BASE64:
        im = im or Image.open(path).convert("RGB")
        copy = im.copy()
        copy.thumbnail((dim, dim), Image.LANCZOS)
        buf = io.BytesIO()
        copy.save(buf, "JPEG", quality=quality, optimize=True)
        encoded = base64.b64encode(buf.getvalue()).decode()
        dim, quality = int(dim * 0.85), max(70, quality - 5)
    return encoded


class JournalClient:
    def __init__(self, origin: str, secret: str, session=None, clock=time.time):
        try:
            parts = urlsplit(origin.rstrip("/"))
        except ValueError:
            parts = urlsplit("")
        if not (
            parts.scheme == "https"
            and parts.hostname
            and not (parts.path or parts.query or parts.fragment)
            and not any(c.isspace() for c in origin)
        ):
            raise JournalError("the journal origin must be an https:// address with no path")
        if not secret:
            raise JournalError("GMS_JOURNAL_SECRET is not set")
        if session is None:
            import requests

            session = requests.Session()
        self.origin, self.secret, self.session, self.clock = (
            origin.rstrip("/"),
            secret,
            session,
            clock,
        )

    def _call(self, method: str, path: str, payload: dict | None = None) -> dict:
        body = json.dumps(payload, separators=(",", ":")) if payload is not None else ""
        ts = str(int(self.clock()))
        headers = {"X-Journal-Ts": ts, "X-Journal-Sig": sign(self.secret, method, path, ts, body)}
        if method == "POST":
            headers["Content-Type"] = "application/json"
        response = self.session.request(
            method,
            self.origin + path,
            data=body.encode() if body else None,
            headers=site_headers(headers),
            timeout=60,
        )
        if not 200 <= response.status_code <= 299:
            raise JournalError(
                f"journal server refused {method} {path} ({response.status_code}): "
                f"{response.text[:300]}"
            )
        return response.json() if response.text else {}

    def day(self, slug: str, n: int) -> dict | None:
        data = self._call("GET", f"/api/journal/{slug}")
        return (data.get("days") or {}).get(str(n))

    def upload(self, slug: str, path: Path) -> str:
        key = str(
            self._call("POST", f"/api/journal/{slug}/photo", {"data": photo_b64(path)}).get(
                "key", ""
            )
        )
        if not KEY.match(key):
            raise JournalError(f"the server gave no photo key for {path.name}")
        return key

    def save_day(
        self,
        slug: str,
        n: int,
        heading: str,
        text: str,
        keys: list[str],
        alts: list[str] | None = None,
        place: dict | None = None,
        draft: bool = False,
    ) -> dict:
        """Save day ``n``; ``draft`` saves it as a draft the site keeps off the public page until
        the day's Approve. Returns the site's answer (a site with drafts names ``draft`` in it)."""
        photos = []
        for i, k in enumerate(keys):
            alt = " ".join(str((alts or [])[i] if i < len(alts or []) else "").split())
            photos.append({"key": k, "alt": alt[:MAX_ALT]} if alt else {"key": k})
        payload = {"heading": heading, "text": text, "photos": photos}
        place = clean_place(place)
        if place:
            payload["place"] = place
        if draft:
            payload["draft"] = True
        return self._call("POST", f"/api/journal/{slug}/day/{n}", payload)


def clean_place(place: dict | None) -> dict:
    """The save payload's ``place``: only non-empty fields, each within the
    site's limits (line 200, country/region/area 60, up to 8 ``#Tag``s)."""
    out: dict = {}
    for key, limit in (("line", 200), ("country", 60), ("region", 60), ("area", 60)):
        value = " ".join(str((place or {}).get(key) or "").split())[:limit]
        if value:
            out[key] = value
    tags = [
        t for t in (place or {}).get("hashtags") or [] if isinstance(t, str) and HASHTAG.match(t)
    ]
    if tags:
        out["hashtags"] = tags[:8]
    return out


def fetch_trips(origin: str, session=None, timeout: float = 20.0) -> str:
    """The site's public ``/journal-trips.json`` (no signing, no redirects)."""
    if session is None:
        import requests

        session = requests.Session()
    url = origin.rstrip("/") + "/journal-trips.json"
    try:
        response = session.get(url, timeout=timeout, allow_redirects=False, headers=site_headers())
    except Exception as exc:  # any network failure: the caller asks for --trip/--day
        raise JournalError(f"could not read {url} ({type(exc).__name__}: {exc})") from exc
    if response.status_code != 200:
        raise JournalError(f"could not read {url} (HTTP {response.status_code})")
    if len(response.text) > MAX_TRIPS_BYTES:
        raise JournalError(f"{url} is over {MAX_TRIPS_BYTES // 1024} KB")
    return response.text


def _zone(name) -> timezone | ZoneInfo:
    """The trip's ``timezone`` (an IANA name; the site defaults it to "UTC");
    UTC for a missing or unknown one."""
    if isinstance(name, str) and name.strip():
        try:
            return ZoneInfo(name.strip())
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return timezone.utc


def trip_date(taken, zone) -> date:
    """The calendar date of a capture time in the trip's time zone. A time with
    a UTC offset (EXIF ``OffsetTimeOriginal``) is converted; a camera's plain
    local time is already the trip's local time; a ``date`` is kept."""
    if isinstance(taken, datetime):
        if taken.tzinfo is not None:
            return taken.astimezone(zone).date()
        return taken.date()
    return taken


def _trips(text: str) -> list[tuple[str, date, int | None, timezone | ZoneInfo]]:
    try:
        trips = json.loads(text).get("trips")
    except (TypeError, ValueError, AttributeError):
        raise JournalError("the site's trip list is malformed") from None
    if not isinstance(trips, list):
        raise JournalError("the site's trip list is malformed (no trips list)")
    out = []
    for trip in trips:
        if not isinstance(trip, dict):
            continue
        slug, start, days = trip.get("slug"), trip.get("start"), trip.get("days")
        if not (isinstance(slug, str) and SLUG.match(slug) and isinstance(start, str)):
            continue
        try:
            first = date.fromisoformat(start)
        except ValueError:
            continue
        ok = isinstance(days, int) and not isinstance(days, bool) and days >= 1
        out.append((slug, first, days if ok else None, _zone(trip.get("timezone"))))
    return out


def trip_zone_name(trips_text: str, slug: str) -> str:
    """The journey's own ``timezone`` in the site's trip list, as written; "" when
    the list does not name one (the site's UTC default is not a zone anyone chose)."""
    try:
        trips = json.loads(trips_text).get("trips")
    except (TypeError, ValueError, AttributeError):
        return ""
    for trip in trips if isinstance(trips, list) else []:
        if isinstance(trip, dict) and trip.get("slug") == slug:
            name = trip.get("timezone")
            return name.strip() if isinstance(name, str) else ""
    return ""


BASE_REGION_KEY = "base_region"
BASE_REGIONS_KEY = "base_regions"


def _day_range_region(entries, day: int) -> tuple[str, str]:
    """``(region, why)`` from ``trip.base_regions`` for ``day``: a list of
    ``{from_day, to_day, region}``, both days inclusive (``to_day`` defaults to
    ``from_day``). Entries that are not well formed are skipped and named in
    ``why``; two entries giving different regions for the day give none."""
    if entries is None:
        return "", ""
    if not isinstance(entries, list):
        return "", f"trip.{BASE_REGIONS_KEY} is not a list, so it was not used"
    hits: list[tuple[str, int, int]] = []
    bad = 0
    for entry in entries:
        start = entry.get("from_day") if isinstance(entry, dict) else None
        stop = entry.get("to_day", start) if isinstance(entry, dict) else None
        region = entry.get("region") if isinstance(entry, dict) else None
        valid = (
            all(isinstance(n, int) and not isinstance(n, bool) for n in (start, stop))
            and start <= stop
            and isinstance(region, str)
            and region.strip()
        )
        if not valid:
            bad += 1
        elif start <= day <= stop:
            hits.append((" ".join(region.split()), start, stop))
    skipped = (
        f"{bad} entr{'y' if bad == 1 else 'ies'} of trip.{BASE_REGIONS_KEY} not well formed, skipped"
        if bad
        else ""
    )
    if len({h[0] for h in hits}) > 1:
        names = ", ".join(sorted({h[0] for h in hits}))
        why = f"trip.{BASE_REGIONS_KEY} gives Day {day} more than one region ({names}), so none was used"
        return "", "; ".join(x for x in (why, skipped) if x)
    if hits:
        region, start, stop = hits[0]
        days = f"Day {start}" if start == stop else f"Days {start}-{stop}"
        return region, f"trip.{BASE_REGIONS_KEY} ({days})"
    return "", "; ".join(
        x for x in (f"no trip.{BASE_REGIONS_KEY} entry covers Day {day}", skipped) if x
    )


def journey_base_region(
    site_root: Path | None, slug: str, day: int | None = None
) -> tuple[str, str]:
    """``(region, note)``: the county (or broader region) of the journey's base on
    ``day``, from the journey's own file (``<photos.site_root>/content/journeys/<slug>.md``).
    ``trip.base_regions``, a list of ``{from_day, to_day, region}``, gives it per day or
    day range; a day no entry covers (or no ``day``) falls back to ``trip.base_region``.
    A day whose notes name no place and whose photos have no GPS is labelled with it.
    ``("", why)`` when neither is set or the file cannot be read; never a guess."""
    if not site_root:
        return "", "photos.site_root is not configured, so the journey's base county is unknown"
    path = Path(site_root).expanduser() / "content" / "journeys" / f"{slug}.md"
    if not SLUG.match(slug or "") or not path.is_file():
        return "", f"no journey file {path}, so the journey's base county is unknown"
    from ..pipeline.journal_publisher import load_journey

    try:
        doc, _ = load_journey(path)
    except Exception as exc:  # a broken file must not stop the day: said instead
        return "", f"{path.name} unreadable ({type(exc).__name__}: {exc})"
    trip = doc.get("trip") if isinstance(doc, dict) else None
    trip = trip if isinstance(trip, dict) else {}
    ranged, range_why = (
        ("", "") if day is None else _day_range_region(trip.get(BASE_REGIONS_KEY), day)
    )
    if ranged:
        return ranged, f"{range_why} in {path.name}"
    value = trip.get(BASE_REGION_KEY)
    lead = f"{range_why}; " if range_why else ""
    if not isinstance(value, str) or not value.strip():
        return "", f"{lead}{path.name} sets no trip.{BASE_REGION_KEY} (the journey's base county)"
    return " ".join(value.split()), f"{lead}trip.{BASE_REGION_KEY} in {path.name}"


def resolve_trip_day(trips_text: str, slug: str | None, dates, day: int | None) -> tuple[str, int]:
    """The journey slug and day number for photos taken at ``dates``.

    ``dates`` are capture times (or dates); each becomes a calendar date in the
    trip's ``timezone``. Day N of a journey is ``start + N - 1`` (the numbering
    the journal page uses), and a date is inside a journey from ``start``
    through ``start + days - 1``, where ``days`` is the site's posting window
    (``journal_days``, else ``duration_days``). With ``slug`` given, its start
    comes from the list; without, the one journey whose window covers every
    date is used. The day is computed only when all the photos share one date;
    a recap day spanning several needs ``--day``. Anything ambiguous raises
    ``JournalError`` saying what to pass."""
    trips = _trips(trips_text)

    def local(trip) -> list[date]:
        return sorted({trip_date(d, trip[3]) for d in dates})

    def inside(trip) -> bool:
        return all(
            (d - trip[1]).days >= 0 and (trip[2] is None or (d - trip[1]).days < trip[2])
            for d in local(trip)
        )

    if slug:
        match = [t for t in trips if t[0] == slug]
        if not match:
            raise JournalError(f"journey {slug!r} is not in the site's trip list; pass --day")
        chosen = match[0]
    else:
        if not dates:
            raise JournalError("no photo has a capture date; pass --trip and --day")
        cover = [t for t in trips if inside(t)]
        taken = sorted({trip_date(d, timezone.utc) for d in dates})
        if len(cover) != 1:
            why = "no journey" if not cover else f"{len(cover)} journeys"
            raise JournalError(
                f"{why} in the site's trip list cover{'s' if not cover else ''} "
                f"{taken[0]}..{taken[-1]}; pass --trip"
            )
        chosen = cover[0]
    taken = local(chosen)
    if day is not None:
        return chosen[0], day
    if len(taken) != 1:
        raise JournalError(
            "the photos were taken on "
            + (f"{len(taken)} different dates" if taken else "no known date")
            + "; pass --day"
        )
    n = (taken[0] - chosen[1]).days + 1
    if n < 1:
        raise JournalError(f"the photos ({taken[0]}) predate journey {chosen[0]!r}; pass --day")
    if chosen[2] is not None and n > chosen[2]:
        raise JournalError(
            f"the photos ({taken[0]}) are after journey {chosen[0]!r}'s "
            f"{chosen[2]}-day window; pass --day"
        )
    return chosen[0], n


def day_digest(day: dict | None) -> str:
    """The site's day as svc-media-bridge fingerprints it (journal_cleanup._marker):
    sha256 of its sorted JSON without the ``draft`` flag; "" for no day."""
    if not isinstance(day, dict):
        return ""
    held = {k: v for k, v in day.items() if k != "draft"}
    return hashlib.sha256(json.dumps(held, sort_keys=True).encode()).hexdigest()


def publish(
    client: JournalClient,
    slug: str,
    n: int,
    picks: Path,
    replace: bool = False,
    alts: dict[str, str] | None = None,
    place: dict | None = None,
    draft: bool = True,
    expect_digest: str | None = None,
) -> dict:
    """Upload the picks folder's photos and save the day, with each photo's
    description (``alts``, by file name) and the ``place`` when given: as a draft by
    default (the site keeps it off the public page until the day's Approve), public
    with ``draft=False``. Refuses an existing day without ``replace``.

    The result's ``draft`` is what the site's signed read-back says, never what was
    asked: the site keeps an already public day public on an edit, and a site
    without drafts drops the flag and shows the day at once. ``site_has_drafts`` is
    the site's own word on that: a site that knows drafts answers a save with a
    ``draft`` field, one that does not answers without it. No host is assumed.

    ``expect_digest`` (:func:`day_digest` of the day as the caller read it before
    the model ran): a day that reads differently now was edited meanwhile (a hand
    edit) and is refused before any upload, so it is never written over."""
    if not SLUG.match(slug):
        raise JournalError(f"bad trip slug {slug!r}")
    lines = (picks / "post.txt").read_text(encoding="utf-8").strip().split("\n")
    if not lines or not lines[0].startswith("# "):
        raise JournalError("post.txt must start with '# Heading'")
    heading, text = lines[0][2:].strip(), "\n".join(lines[1:]).strip()
    photos = sorted(p for p in picks.iterdir() if re.fullmatch(r"\d{2}\.jpg", p.name))[:MAX_PHOTOS]
    existing = client.day(slug, n)
    if expect_digest is not None and day_digest(existing) != expect_digest:
        raise JournalError(
            "the day changed on the site since it was read (a hand edit?); nothing was replaced"
        )
    if existing and not replace:
        raise JournalError(
            f"day {n} is already on the site ({existing.get('heading', '')!r}); "
            "use --replace to overwrite it"
        )
    keys = [client.upload(slug, p) for p in photos]
    answer = client.save_day(
        slug,
        n,
        heading,
        text,
        keys,
        [(alts or {}).get(p.name, "") for p in photos],
        place,
        draft=draft,
    )
    saved = client.day(slug, n) or {}
    if saved.get("heading") != heading or len(saved.get("photos") or []) != len(keys):
        raise JournalError(f"day {n} did not read back as saved")
    return {
        "heading": heading,
        "photos": len(keys),
        "replaced": bool(existing),
        "draft": saved.get("draft") is True,
        "was_public": bool(existing) and existing.get("draft") is not True,
        "site_has_drafts": isinstance((answer or {}).get("draft"), bool),
    }
