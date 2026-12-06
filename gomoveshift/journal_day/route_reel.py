"""``journal-day --route-reel``: an optional 9:16 Route Story map reel for the day.

Opt-in only. It reuses the Route Story renderer (``pipeline/route_story/film.py``)
through a launch profile, as the drive's trail film does (``drive_phases/
trail_film.py``): the profile names the credited map rasters for the area; the day's
own GPX, date, photos, output and privacy override whatever it holds.

- **Size and length.** 1080x1920, the ``social`` preset, whose ceiling is
  ``MAX_SECONDS``: the shortest of the platforms' reel limits this pipeline posts
  to (Facebook Reels 90 s; Instagram Reels and YouTube Shorts allow more,
  ``day_reels.MAX_SHORT_SECONDS``). With no ``--route-reel-seconds`` the length
  follows the day (intro, every photo, the clip, the map) up to that ceiling; a
  given length is clamped to ``MIN_SECONDS..MAX_SECONDS``.
- **Every photo.** The film runs ``--every-photo``: no look-alike pick, no stills
  cap, no preset photo limit. Each photo keeps its seconds and the map gives way;
  a day that cannot fit every photo in the ceiling is refused before anything
  renders, never cut to fit.
- **Place names.** From the day's GeoNames gazetteer (``route_labels``): the map
  names the towns, villages, peaks, beaches, headlands, islands and bays around the
  track, and every photo stop is captioned with where it was taken (a nearby
  feature and the county, or the county alone). A photo with no place name refuses
  the reel, named.
- **Enhanced stills.** Each photo shows its enhanced file (``journal_day.enhance``,
  ``photos.pixels``), graded once, read as is (``--still-source pregraded``); the
  original is staged beside it only for its EXIF capture time. A photo with no
  enhanced file refuses the reel.
- **Text.** The renderer's portrait layout keeps its text inside
  ``reel_safe_zone`` (``route_story/layout.py``), and day-reels burns its title card
  and site line by the same zone, as for every other reel.
- **Privacy.** Nothing is trimmed off the track's ends: a walk whose GPS was
  switched on late, or one that starts at an Airbnb or hotel, keeps every metre.
  Home is kept off the map by its road: ``photos.route_reel_privacy_roads``
  (``FILE[,BUFFER_M]``, a GeoJSON of the road's whole geometry written once by
  ``gomoveshift privacy-road``) hides everything within the buffer (default 1 km)
  of that road, side roads and driveways included (``--privacy-road``), and the
  map's place names are found from the track outside it.
  ``photos.route_reel_privacy_zones`` (``LAT,LON,RADIUS_M``) adds circles. Every
  still also passes the renderer's own blur and EXIF-strip gate.
- **Driving.** The film runs ``--fast-driving``: a drive (sustained 20 km/h or
  faster) stays on the map and plays in a few seconds; the walk keeps its pace.
- **Rasters.** A profile is required (``--route-reel-profile`` or
  ``photos.route_reel_profile``): one launch profile YAML, or a folder of them, of
  which the day takes the one whose local raster covers its track (the smallest
  such), so a new area is a new profile file, never a code change. A profile whose
  local raster does not cover the track, or a folder with none that does, is refused
  early as ``missing raster for <area>: ...``, never a silent skip.
- **Photos.** A picked photo the map cannot place (no ``OffsetTimeOriginal``, or taken
  outside the track) refuses the reel, naming it; ``--allow-photo-skip NAME`` (once
  per photo) leaves that one out on purpose.
- **Hand-over.** Rendering runs on a dry run too (nothing leaves the machine). With
  ``--apply`` the film goes to the local day-reels inbox as its own reel
  (``<trip>-day<N>-route``), so the same digest, Approve and receipts as every
  other reel apply.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from datetime import date, timedelta, timezone
from pathlib import Path
from xml.sax.saxutils import escape

WIDTH, HEIGHT = 1080, 1920
PRESET = "social"
#: Facebook Reels' 90 s, the shortest limit of the three platforms, and the social
#: preset's own ``max_seconds``.
MAX_SECONDS = 90.0
#: Shorter than this leaves no map leg worth the name after the intro and recap.
MIN_SECONDS = 15.0
DIR_NAME = "route-reel"
FILM_NAME = "route-reel.mp4"
RECEIPT_NAME = "route-reel.receipt.json"
GPX_NAME = "day-track.gpx"
LABELS_NAME = "map-labels.json"
CAPTIONS_NAME = "stop-captions.json"
PIXELS_DIR = "pixels"
ID_SUFFIX = "-route"
_PROFILE_SUFFIXES = {".yaml", ".yml"}
#: A new track segment starts after a gap this long (the renderer draws no line
#: across it).
SEGMENT_GAP_S = 600
_PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff"}
#: Profile keys the day always sets itself (a profile's own values are replaced).
DAY_KEYS = ("gpx", "recorded-on", "photos-dir", "output", "receipt", "preset", "width",
            "height", "target-seconds", "map-seconds", "privacy-zone", "labels-json",
            "photo-captions-json", "every-photo", "still-source", "pixels-dir",
            "no-best-pick", "keep", "trim-start-m", "trim-end-m", "privacy-road",
            "fast-driving")  # fmt: skip


class RouteReelError(ValueError):
    """Why the route reel cannot be made; said before anything renders."""


@dataclass
class Plan:
    argv: list[str]
    output: Path
    receipt: Path
    gpx: Path
    seconds: float | None
    photos: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def clamp_seconds(seconds: float | None) -> tuple[float | None, str]:
    """``(seconds, note)``: the asked length inside ``MIN_SECONDS..MAX_SECONDS``;
    ``(None, "")`` when none was asked (the film's length follows the day, up to
    the social preset's ``MAX_SECONDS`` ceiling)."""
    if seconds is None:
        return None, ""
    asked = float(seconds)
    if asked != asked or asked <= 0:  # NaN or not positive
        raise RouteReelError(f"--route-reel-seconds must be positive (got {seconds})")
    got = min(MAX_SECONDS, max(MIN_SECONDS, asked))
    note = "" if got == asked else f"route reel: {asked:g} s clamped to {got:g} s"
    return got, note


def privacy_zones(raw) -> list[str]:
    """The configured circle zones, each checked as ``LAT,LON,RADIUS_M``; none is
    fine."""
    zones = [str(z).strip() for z in raw or [] if str(z).strip()]
    for zone in zones:
        parts = zone.split(",")
        try:
            lat, lon, radius = (float(p) for p in parts)
        except ValueError:
            raise RouteReelError(f"privacy zone {zone!r}: expected LAT,LON,RADIUS_M") from None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180 and radius > 0):
            raise RouteReelError(f"privacy zone {zone!r}: out of range")
    return zones


def privacy_roads(raw) -> list[str]:
    """The configured road zones, each ``FILE[,BUFFER_M]``, every file loaded and
    checked now (a missing or empty road file refuses the reel before the build).
    Only the file is named in a refusal, never the road."""
    from ..pipeline.route_story.route_privacy import load_road_zone, parse_road_spec

    roads = [str(r).strip() for r in raw or [] if str(r).strip()]
    for road in roads:
        try:
            load_road_zone(*parse_road_spec(road))
        except ValueError as exc:
            raise RouteReelError(str(exc)) from None
    return roads


def outside_zones(points, zones_config, roads_config) -> list:
    """The track points outside every privacy zone (with the renderer's smoothing
    margin), so the map's place names never come from inside one."""
    from ..pipeline.route_story.film import DISPLAY_SMOOTHING_MAX_SHIFT_M
    from ..pipeline.route_story.route_privacy import (
        PrivacyZone,
        inside_zones,
        load_road_zone,
        parse_road_spec,
    )

    zones = [
        PrivacyZone(*(float(v) for v in str(z).split(","))) for z in privacy_zones(zones_config)
    ] + [load_road_zone(*parse_road_spec(r)) for r in privacy_roads(roads_config)]
    if not zones:
        return list(points)
    return [
        p for p in points if not inside_zones(p.lat, p.lon, zones, DISPLAY_SMOOTHING_MAX_SHIFT_M)
    ]


def _bounds(value) -> tuple[float, float, float, float] | None:
    try:
        west, south, east, north = (float(v) for v in value)
    except (TypeError, ValueError):
        return None
    return west, south, east, north


def check_rasters(profile: dict, area: str, track_bbox, base: Path) -> list[str]:
    """Refuse a profile whose rasters are missing or do not cover the day's track
    (``track_bbox`` = west, south, east, north). Returns the raster credits."""
    missing = f"missing raster for {area}"
    for key in ("national-raster", "national-credit", "local-raster", "local-credit"):
        if not str(profile.get(key) or "").strip():
            raise RouteReelError(f"{missing}: the profile has no {key}")
    rasters = [profile["national-raster"], profile["local-raster"]]
    for raw in [*rasters, *(profile.get("regional-raster") or [])]:
        path = Path(str(raw))
        path = path if path.is_absolute() else base / path
        if not path.is_file():
            raise RouteReelError(f"{missing}: {path} is not on this machine")
    bounds = _bounds(profile.get("local-bounds"))
    if bounds is None:
        raise RouteReelError(f"{missing}: the profile has no local-bounds WEST SOUTH EAST NORTH")
    west, south, east, north = bounds
    tw, ts, te, tn = track_bbox
    if not (west <= tw and south <= ts and te <= east and tn <= north):
        raise RouteReelError(
            f"{missing}: the local raster covers {west:g},{south:g},{east:g},{north:g} "
            f"(W,S,E,N) but the day's track runs {tw:.4f},{ts:.4f},{te:.4f},{tn:.4f}"
        )
    return [str(profile["national-credit"]), str(profile["local-credit"])]


def profile_files(path: Path) -> list[Path]:
    """The launch profiles a configured profile names: the file itself, or every
    ``*.yaml``/``*.yml`` in the folder (sorted). Refuses a folder with none."""
    path = Path(path)
    if not path.is_dir():
        return [path]
    found = sorted(p for p in path.iterdir() if p.suffix.lower() in _PROFILE_SUFFIXES)
    if not found:
        raise RouteReelError(f"route reel profiles: no .yaml profile in {path}")
    return found


def pick_profile(path: Path, area: str, track_bbox) -> Path:
    """The profile for the day: the file itself, or of a folder's profiles the one
    whose ``local-bounds`` covers ``track_bbox`` (west, south, east, north), the
    smallest such; ties go to the first by name. Refuses when none covers it."""
    files = profile_files(path)
    if len(files) == 1 and not Path(path).is_dir():
        return files[0]
    tw, ts, te, tn = track_bbox
    covering = []
    for file in files:
        bounds = _bounds(load_profile(file, area).get("local-bounds"))
        if bounds is None:
            continue
        west, south, east, north = bounds
        if west <= tw and south <= ts and te <= east and tn <= north:
            covering.append(((east - west) * (north - south), file.name, file))
    if not covering:
        raise RouteReelError(
            f"missing raster for {area}: no profile in {path} has a local raster covering "
            f"the day's track {tw:.4f},{ts:.4f},{te:.4f},{tn:.4f} (W,S,E,N); add one"
        )
    return min(covering)[2]


def load_profile(path: Path | None, area: str) -> dict:
    if path is None or not str(path).strip():
        raise RouteReelError(
            f"missing raster for {area}: no Route Story raster profile; pass "
            "--route-reel-profile or set photos.route_reel_profile to a YAML naming "
            "national-raster, national-credit, local-raster, local-credit and local-bounds"
        )
    from ..pipeline.route_story.profile import ProfileError
    from ..pipeline.route_story.profile import load_profile as load

    try:
        return load(Path(path))
    except ProfileError as exc:
        raise RouteReelError(f"missing raster for {area}: {exc}") from None


def write_day_gpx(points, zone, day: date, path: Path) -> int:
    """The day's merged track as one GPX file, times in the day's zone (the renderer
    picks a calendar day by each timestamp's own offset), a new segment after every
    gap of ``SEGMENT_GAP_S``. Only the points on ``day`` in that zone are written.
    Returns how many."""
    zone = zone or timezone.utc
    kept = [p for p in points if p.time.astimezone(zone).date() == day]
    segments, current, last = [], [], None
    for p in kept:
        if last is not None and (p.time - last.time).total_seconds() > SEGMENT_GAP_S:
            segments.append(current)
            current = []
        current.append(p)
        last = p
    if current:
        segments.append(current)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="gomoveshift journal-day" '
        'xmlns="http://www.topografix.com/GPX/1/1"><trk><name>day</name>',
    ]
    for seg in segments:
        if len(seg) < 2:
            continue
        lines.append("<trkseg>")
        for p in seg:
            ele = f"<ele>{p.ele:.1f}</ele>" if p.ele is not None else ""
            when = escape(p.time.astimezone(zone).isoformat())
            lines.append(
                f'<trkpt lat="{p.lat:.6f}" lon="{p.lon:.6f}">{ele}<time>{when}</time></trkpt>'
            )
        lines.append("</trkseg>")
    lines.append("</trk></gpx>")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sum(len(s) for s in segments if len(s) >= 2)


def _clear(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        if old.is_file() or old.is_symlink():
            old.unlink()


def stage_pixels(photos, staged: list[str], dest: Path) -> None:
    """Copy each staged photo's enhanced file into ``dest`` as
    ``<photo name><enhanced suffix>`` (``hud.pregraded_pixels``). Refuses, naming
    each, a photo with no enhanced file: the reel never shows a raw photo."""
    from .photos import pixels

    _clear(dest)
    by_id = {p.id: p for p in photos}
    raw = []
    for name in staged:
        try:
            source = Path(pixels(by_id[name]))
        except ValueError:
            raw.append(name)
            continue
        shutil.copy2(source, dest / f"{name}{source.suffix}")
    if raw:
        raise RouteReelError(f"photos with no enhanced file: {', '.join(raw)}")


def stage_photos(photos, dest: Path, window, allow_skip=()) -> tuple[list[str], list[str]]:
    """Copy the day's picked photos into ``dest`` (the renderer reads a whole folder
    and refuses media it cannot place). A photo needs a capture time with its own
    UTC offset (the renderer's rule) inside ``window`` (the track's first and last
    instants) or within the renderer's bookend reach of it
    (``film.BOOKEND_MAX_OUTSIDE_S``, played as "Before/After the trail"). A photo
    that cannot be placed is refused, named, unless its name is in ``allow_skip``
    (``--allow-photo-skip``). Returns ``(staged, notes)``."""
    from ..pipeline.route_story.film import BOOKEND_MAX_OUTSIDE_S

    _clear(dest)
    staged, left = [], []
    reach = timedelta(seconds=BOOKEND_MAX_OUTSIDE_S)
    start, end = window[0] - reach, window[1] + reach
    for p in photos:
        if Path(p.path).suffix.lower() not in _PHOTO_SUFFIXES:
            continue
        if p.taken is None or p.offset is None:
            left.append((p.id, "no OffsetTimeOriginal"))
            continue
        utc = (p.taken - p.offset).replace(tzinfo=timezone.utc)
        if not (start <= utc <= end):
            left.append((p.id, "taken more than 6 h outside the track"))
            continue
        # A copy, not a link: the renderer reads only regular source files.
        shutil.copy2(p.path, dest / p.id)
        staged.append(p.id)
    allowed = set(allow_skip)
    refused = [f"{name} ({why})" for name, why in left if name not in allowed]
    if refused:
        raise RouteReelError(
            f"photos the map cannot place: {', '.join(refused)}; fix their capture "
            "time or pass --allow-photo-skip <name> for each to leave it out"
        )
    shown = [f"{name} ({why})" for name, why in left]
    notes = [f"route reel: left out {', '.join(shown)}"] if shown else []
    return staged, notes


def plan(
    *,
    out: Path,
    track,
    zone,
    day: date,
    photos,
    profile_path: Path | None,
    zones_config,
    area: str,
    seconds: float | None = None,
    clip: Path | None = None,
    allow_photo_skip=(),
    gazetteer: Path | None = None,
    roads_config=(),
) -> Plan:
    """Everything checked, the day's GPX written and the photos staged; the
    renderer's argv built (not run). Raises :class:`RouteReelError`."""
    if not track:
        raise RouteReelError("no GPX track for the day: a route reel needs one")
    zones = privacy_zones(zones_config)
    roads = privacy_roads(roads_config)
    if profile_path is None or not str(profile_path).strip():
        load_profile(None, area)  # refuses: no profile configured
    lats = [p.lat for p in track.points]
    lons = [p.lon for p in track.points]
    bbox = (min(lons), min(lats), max(lons), max(lats))
    profile_path = pick_profile(Path(profile_path), area, bbox)
    profile = load_profile(profile_path, area)
    base = Path(profile_path).parent
    check_rasters(profile, area, bbox, base)
    for key in ("national-raster", "local-raster"):
        if not Path(str(profile[key])).is_absolute():
            profile[key] = str(base / str(profile[key]))
    if profile.get("regional-raster"):
        profile["regional-raster"] = [
            str(r) if Path(str(r)).is_absolute() else str(base / str(r))
            for r in profile["regional-raster"]
        ]
    length, note = clamp_seconds(seconds)
    folder = Path(out) / DIR_NAME
    gpx = folder / GPX_NAME
    if write_day_gpx(track.points, zone, day, gpx) < 2:
        raise RouteReelError(f"the GPX track has no points on {day.isoformat()}")
    window = (track.points[0].time, track.points[-1].time + timedelta(0))
    staged, notes = stage_photos(photos, folder / "photos", window, allow_photo_skip)
    stage_pixels(photos, staged, folder / PIXELS_DIR)
    from . import route_labels

    # Only photos taken while the track ran are pinned and captioned; the rest
    # play as bookends with the renderer's own card.
    staged_photos = [
        p
        for p in photos
        if p.id in set(staged)
        and window[0] <= (p.taken - p.offset).replace(tzinfo=timezone.utc) <= window[1]
    ]
    shown_points = outside_zones(track.points, zones, roads)
    if not shown_points:
        raise RouteReelError("the whole track is inside a privacy zone: nothing to map")
    try:
        captions = route_labels.stop_captions(gazetteer, staged_photos, track.points)
        labels = route_labels.map_labels(gazetteer, shown_points)
    except route_labels.PlaceLabelError as exc:
        raise RouteReelError(str(exc)) from None
    labels_path, captions_path = folder / LABELS_NAME, folder / CAPTIONS_NAME
    labels_path.write_text(json.dumps(labels, ensure_ascii=False, indent=1) + "\n", "utf-8")
    captions_path.write_text(
        json.dumps(captions, ensure_ascii=False, indent=1, sort_keys=True) + "\n", "utf-8"
    )
    output, receipt = folder / FILM_NAME, folder / RECEIPT_NAME
    for key in DAY_KEYS:
        profile.pop(key, None)
    profile.update(
        {
            "gpx": str(gpx),
            "recorded-on": day.isoformat(),
            "photos-dir": str(folder / "photos"),
            "output": str(output),
            "receipt": str(receipt),
            "preset": PRESET,
            "width": WIDTH,
            "height": HEIGHT,
            "every-photo": True,
            "fast-driving": True,
            "labels-json": str(labels_path),
            "photo-captions-json": str(captions_path),
            "still-source": "pregraded",
            "pixels-dir": str(folder / PIXELS_DIR),
        }
    )
    if zones:
        profile["privacy-zone"] = zones
    if roads:
        profile["privacy-road"] = roads
    if length is not None:
        profile["target-seconds"] = length
    if clip is not None:
        profile["source-video"] = [str(clip)]
    from ..pipeline.route_story.profile import (
        ProfileError,
        build_film_argv,
        film_parser,
        unverified_values,
    )

    try:
        argv = build_film_argv(film_parser(), profile)
    except ProfileError as exc:
        raise RouteReelError(f"route reel profile {profile_path}: {exc}") from None
    unverified = unverified_values(argv)
    if unverified:
        raise RouteReelError(
            f"route reel profile {profile_path} has unverified value(s): {unverified}"
        )
    warnings = ([note] if note else []) + notes
    return Plan(argv, output, receipt, gpx, length, staged, warnings)


def render(the_plan: Plan, runner=None) -> None:
    """Run the renderer (``film.main``); raises :class:`RouteReelError` on a failure."""
    if runner is None:
        from ..pipeline.route_story import film

        runner = film.main
    try:
        code = runner(the_plan.argv)
    except Exception as exc:  # the renderer's own refusals carry the reason
        raise RouteReelError(f"route reel render failed: {type(exc).__name__}: {exc}") from None
    if code not in (0, None) or not the_plan.output.is_file():
        raise RouteReelError(
            f"route reel render failed (exit {code}); no film at {the_plan.output}"
        )


def reel_id(trip: str, day: int) -> str:
    return f"{trip}-day{day}{ID_SUFFIX}"


def local_day(points, zone) -> date | None:
    if not points:
        return None
    return points[0].time.astimezone(zone or timezone.utc).date()
