"""Each photo's place from the day's GPS track, in the owner's order of sources.

The order, for each photo (decided by the owner, 2026-12-05):

1. **The GPX track.** The photo's own capture time (EXIF ``DateTimeOriginal``) matched
   to the track GPSLogger for Android records on his phone (``*.gpx``, one point a
   minute, GPS off between points). The track wins over every other source, a voice
   note's time included.
2. **A voice note's time**, only when no track covers the photo: the recording time
   of a note (Samsung Voice Recorder) with its coordinates. A recording can be saved
   some time after the moment it is about, so a photo placed this way is flagged as
   possibly lagging. The notes come as ``voice-notes.json`` (``gms.voice_notes/v1``:
   each recording's time and the coordinates it carries), or as the phone's own
   files (a folder of them, or one): speech-to-text transcripts (``transcripts``:
   each segment at the file name's local time plus its offset) or audio recordings
   (the container's ``creation_time`` from ffprobe, else a ``YYYYMMDD_HHMMSS`` file
   name in the day's time zone). Neither carries GPS: its coordinates are the GPX
   track's at that time (:meth:`Track.match`, the same ``MATCH_MAX_GAP_S`` rule as a
   photo). A file with no time, or a moment with no track, places nothing and is
   said in a warning.
3. **The Google location route** (``gps.resolve``: EXIF GPS from a Google Photos full
   original, else a map pin in ``gps-sidecar.json``).
4. **The day's county**, when none of the above gives the photo a fix.

Times or places dictated inside the notes' text are never a source: the notes are
the story only.

Time zones. GPX times are UTC. A camera's ``DateTimeOriginal`` is its local wall
time; it is put on the UTC line by the photo's own ``OffsetTimeOriginal`` when the
camera wrote one, else by the day's configured time zone (``--time-zone``, or the
journey's ``timezone`` in the site's trip list). With neither, the photo is not
matched to the track or a voice note (said in a warning), never guessed.

Matching (:meth:`Track.match`): the nearest track point within
``MATCH_MAX_GAP_S``; between two points no more than ``INTERPOLATE_MAX_SPAN_S``
apart the position is interpolated, otherwise the nearest point's own position
stands. Farther than ``MATCH_MAX_GAP_S`` from every point is "no track" for that
photo, and the next source is tried.

Nothing here touches the network; ``gpx_drive`` fetches the day's files from Drive
into a local folder first.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import gps as gp
from . import transcripts

#: A photo farther than this from every track point has no track (next source).
MATCH_MAX_GAP_S = 600
#: Two bracketing points at most this far apart are interpolated between; farther
#: apart (the logger stopped, or lost the sky), the nearest point's position stands.
INTERPOLATE_MAX_SPAN_S = 300
#: A voice note recorded within this of the photo lends it its coordinates.
VOICE_MAX_GAP_S = 900

GPX = "gpx-track"  # ``photo.gps_source`` for a track fix
VOICE = "voice-note"  # ... for a voice note's fix
VOICE_FLAG = "voice-note time: the recording may lag the photo"
VOICE_SCHEMA = "gms.voice_notes/v1"
VOICE_NAME = "voice-notes.json"
#: The phone's own voice-memo files, read with ffprobe (no GPS in them).
AUDIO_SUFFIXES = (".m4a", ".mp3", ".wav", ".ogg", ".3gp", ".aac")
#: ``20261205_111327`` in a file name (Samsung Voice Recorder style; the format is not
#: verified), read only when the container has no ``creation_time``.
NAME_STAMP = re.compile(r"(?<!\d)(\d{8})_(\d{6})(?!\d)")
#: A container ``creation_time`` before this is an unset clock, not a recording time.
AUDIO_EARLIEST = datetime(2000, 1, 1, tzinfo=timezone.utc)
AUDIO_TIME_META = "creation_time"  # how an audio note's time was read
AUDIO_TIME_NAME = "file name"

TIME_OFFSET = "OffsetTimeOriginal"
TIME_ZONE = "the day's time zone"


@dataclass(frozen=True)
class TrackPoint:
    time: datetime  # aware, UTC
    lat: float
    lon: float
    ele: float | None = None
    file: str = ""


@dataclass(frozen=True)
class Match:
    lat: float
    lon: float
    how: str  # "interpolated" | "nearest point"
    gap_s: float  # seconds to the nearest track point


def _local(tag: str) -> str:
    return tag.rpartition("}")[2]


def parse_time(text: str | None) -> datetime | None:
    """A GPX ``<time>`` as an aware UTC datetime; None when unreadable. GPX times are
    UTC by the standard, so a value with no offset is read as UTC."""
    if not text:
        return None
    try:
        when = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        return when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc)


def parse_gpx(path: Path) -> tuple[list[TrackPoint], list[str]]:
    """``(points, warnings)`` of one GPX file (GPX 1.0 or 1.1, any namespace).
    A point with no usable time, latitude or longitude is dropped and counted; a
    file that is not XML gives no points and a warning. Parsed with defusedxml (a
    GPX file is outside input)."""
    import defusedxml.ElementTree as ET  # noqa: N817
    from defusedxml.common import DefusedXmlException

    name = Path(path).name
    try:
        root = ET.parse(str(path)).getroot()
    except (ET.ParseError, DefusedXmlException, OSError) as exc:
        return [], [f"GPX {name}: unreadable, not used ({type(exc).__name__})"]
    points, dropped = [], 0
    for elem in root.iter():
        if _local(elem.tag) != "trkpt":
            continue
        children = {_local(c.tag): c.text for c in elem}
        when = parse_time(children.get("time"))
        lat, lon = elem.attrib.get("lat"), elem.attrib.get("lon")
        if when is None or not gp.usable(lat, lon):
            dropped += 1
            continue
        try:
            ele = float(children["ele"]) if children.get("ele") else None
        except ValueError:
            ele = None
        if ele is not None and not math.isfinite(ele):
            ele = None
        points.append(TrackPoint(when, round(float(lat), 6), round(float(lon), 6), ele, name))
    warnings = []
    if dropped:
        warnings.append(
            f"GPX {name}: {dropped} point(s) without a usable time or position left out"
        )
    return points, warnings


@dataclass(frozen=True)
class Track:
    """Every point of the day's GPX files, in time order, one point per instant."""

    points: tuple[TrackPoint, ...] = ()
    files: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.points)

    def match(self, utc: datetime) -> Match | None:
        """Where the track puts ``utc`` (aware), or None when no point is within
        ``MATCH_MAX_GAP_S``. A naive time raises ``ValueError``: matched against a UTC
        track it would place the photo hours of longitude away."""
        if utc.tzinfo is None:
            raise ValueError("Track.match needs an aware time")
        if not self.points:
            return None
        utc = utc.astimezone(timezone.utc)
        i = bisect_left(self.points, utc, key=lambda p: p.time)
        before = self.points[i - 1] if i > 0 else None
        after = self.points[i] if i < len(self.points) else None
        if after is not None and after.time == utc:
            return Match(after.lat, after.lon, "track point", 0.0)
        gaps = []
        if before is not None:
            gaps.append(((utc - before.time).total_seconds(), before))
        if after is not None:
            gaps.append(((after.time - utc).total_seconds(), after))
        gap, nearest = min(gaps, key=lambda g: g[0])
        if gap > MATCH_MAX_GAP_S:
            return None
        if before is not None and after is not None:
            span = (after.time - before.time).total_seconds()
            if span <= INTERPOLATE_MAX_SPAN_S:
                k = (utc - before.time).total_seconds() / span
                return Match(
                    round(before.lat + k * (after.lat - before.lat), 6),
                    round(before.lon + k * (after.lon - before.lon), 6),
                    "interpolated",
                    gap,
                )
        return Match(nearest.lat, nearest.lon, "nearest point", gap)


def gpx_files(folder: Path | None) -> list[Path]:
    """The ``*.gpx`` files directly in ``folder`` (not its subfolders), by name."""
    if folder is None or not Path(folder).is_dir():
        return []
    return sorted(p for p in Path(folder).iterdir() if p.is_file() and p.suffix.lower() == ".gpx")


def load_track(paths) -> tuple[Track, list[str]]:
    """One :class:`Track` from several GPX files (GPSLogger starts a new file when
    logging restarts, and its uploads can overlap). Points are merged in time order;
    where two files hold the same instant, the file first by name keeps it."""
    merged: dict[datetime, TrackPoint] = {}
    warnings, files, overlap = [], [], 0
    for path in sorted(paths, key=lambda p: Path(p).name):
        points, notes = parse_gpx(Path(path))
        warnings += notes
        if points:
            files.append(Path(path).name)
        for pt in points:
            if pt.time in merged:
                overlap += 1
                continue
            merged[pt.time] = pt
    if overlap:
        warnings.append(f"GPX: {overlap} point(s) repeated across files; the first file's kept")
    ordered = tuple(merged[t] for t in sorted(merged))
    return Track(ordered, tuple(files)), warnings


def zone_named(name: str | None) -> tzinfo | None:
    """An IANA zone (``Europe/Dublin``); None for none. Raises ``ValueError`` for a
    name the zone database does not know (never silently UTC)."""
    if not name or not name.strip():
        return None
    try:
        return ZoneInfo(name.strip())
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"time zone {name!r} is not a known IANA zone name") from None


def photo_utc(photo, zone: tzinfo | None) -> tuple[datetime | None, str]:
    """``(UTC capture time, how it was put on the UTC line)``; ``(None, why not)``
    when the photo has no capture time, or neither an ``OffsetTimeOriginal`` nor a
    configured day time zone."""
    if photo.taken is None:
        return None, "no capture time"
    if photo.taken.tzinfo is not None:
        return photo.taken.astimezone(timezone.utc), TIME_OFFSET
    if photo.offset is not None:
        return (photo.taken - photo.offset).replace(tzinfo=timezone.utc), TIME_OFFSET
    if zone is not None:
        return photo.taken.replace(tzinfo=zone).astimezone(timezone.utc), TIME_ZONE
    return None, "no time zone (no OffsetTimeOriginal and no --time-zone)"


@dataclass(frozen=True)
class VoiceNote:
    file: str
    at: datetime  # aware UTC
    lat: float
    lon: float


def is_audio(path: Path) -> bool:
    return Path(path).suffix.lower() in AUDIO_SUFFIXES


def load_voice_notes(
    path: Path | None, track: Track | None = None, zone: tzinfo | None = None, probe=None
) -> tuple[list[VoiceNote], list[str]]:
    """``(notes, warnings)`` from ``--voice-notes``; ``([], [])`` when there is none.

    The phone's own recordings are placed by the day's ``track`` in ``zone``: a
    ``.txt`` file is a speech-to-text transcript (:func:`load_transcript_notes`), a
    file with an audio suffix (``AUDIO_SUFFIXES``) a recording
    (:func:`load_audio_notes`), and a folder holds either or both. Any other file is
    ``gms.voice_notes/v1``. Each note: ``file`` (the recording's name),
    ``recorded_at`` (the recording's own timestamp, ISO-8601 with a UTC offset) and
    ``lat``/``lon`` (the position the recording itself carries). A note without
    coordinates places nothing and is left out, said in a warning; a file that is not
    that schema raises ``ValueError``."""
    if path is None:
        return [], []
    path = Path(path)
    if path.is_dir():
        texts, audio = transcripts.files(path), audio_files(path)
        if not texts and not audio:
            kinds = ", ".join((transcripts.SUFFIX, *AUDIO_SUFFIXES))
            return [], [f"voice notes: no transcripts or audio files ({kinds}) in {path.name}"]
        notes, warnings = load_transcript_notes(texts, track, zone)
        if audio:
            more, more_warnings = load_audio_notes(audio, track, zone, probe)
            notes, warnings = notes + more, warnings + more_warnings
        return sorted(notes, key=lambda n: (n.at, n.file)), warnings
    if not path.is_file():
        return [], []
    if path.suffix.lower() == transcripts.SUFFIX:
        return load_transcript_notes([path], track, zone)
    if is_audio(path):
        return load_audio_notes([path], track, zone, probe)
    name = path.name
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{name}: unreadable ({exc})") from None
    if not isinstance(doc, dict) or doc.get("schema") != VOICE_SCHEMA:
        raise ValueError(f"{name}: not a {VOICE_SCHEMA} object")
    rows = doc.get("notes")
    if not isinstance(rows, list):
        raise ValueError(f"{name}: notes must be a list")
    notes, warnings = [], []
    for index, row in enumerate(rows, 1):
        label = f"{name} note {index}"
        if not isinstance(row, dict):
            warnings.append(f"{label} left out: not an object")
            continue
        if row.get("file"):
            label = f"{label} ({row['file']})"
        raw = row.get("recorded_at")
        try:
            when = datetime.fromisoformat(raw) if isinstance(raw, str) else None
        except ValueError:
            when = None
        if when is None or when.tzinfo is None:
            warnings.append(f"{label} left out: recorded_at must be ISO-8601 with a UTC offset")
            continue
        if not gp.usable(row.get("lat"), row.get("lon")):
            warnings.append(f"{label} left out: no usable lat/lon (a time alone places nothing)")
            continue
        notes.append(
            VoiceNote(
                str(row.get("file") or ""),
                when.astimezone(timezone.utc),
                round(float(row["lat"]), 6),
                round(float(row["lon"]), 6),
            )
        )
    return sorted(notes, key=lambda n: (n.at, n.file)), warnings


def audio_files(folder: Path) -> list[Path]:
    """The audio files directly in a folder (not its subfolders), by name."""
    return sorted(p for p in Path(folder).iterdir() if p.is_file() and is_audio(p))


def _offset_label(seconds: int) -> str:
    hours, rest = divmod(seconds, 3600)
    return (
        f"{hours}:{rest // 60:02d}:{rest % 60:02d}"
        if hours
        else f"{rest // 60:02d}:{rest % 60:02d}"
    )


def load_transcript_notes(
    paths, track: Track | None, zone: tzinfo | None
) -> tuple[list[VoiceNote], list[str]]:
    """``(notes, warnings)`` from voice-note transcripts (``transcripts``): one note
    per segment, at the file name's local time in ``zone`` plus the segment's
    offset, with the GPX ``track``'s position at that time. A file left out, and the
    segments with no track point within ``MATCH_MAX_GAP_S`` (no coordinates, so they
    place nothing), are said in warnings. Without a ``zone`` nothing is placed: the
    name's wall time is never guessed onto the UTC line."""
    found, warnings = transcripts.load(paths)
    if found and zone is None:
        names = ", ".join(t.file for t in found)
        warnings.append(
            f"voice note {names} left out: the time in the file name is local, and placing "
            "it needs the day's time zone (--time-zone)"
        )
        return [], warnings
    notes = []
    for t in found:
        missed = 0
        for at, segment in t.segment_times(zone):
            hit = track.match(at) if track else None
            if hit is None:
                missed += 1
                continue
            label = f"{t.file} at {_offset_label(segment.offset_s)}"
            notes.append(VoiceNote(label, at, hit.lat, hit.lon))
        if missed:
            warnings.append(
                f"voice note {t.file}: {missed} of {len(t.segments)} segment(s) have no GPX "
                f"track point within {MATCH_MAX_GAP_S // 60} min, so they have no coordinates "
                "and place nothing"
            )
    return sorted(notes, key=lambda n: (n.at, n.file)), warnings


def probe_creation_time(path: Path) -> str:
    """The container's (else the first stream's) ``creation_time`` tag as ffprobe
    prints it; ``""`` when there is none. Raises ``ValueError`` when ffprobe is not
    installed (no file can be timed then) and ``RuntimeError`` when it cannot read
    this file."""
    argv = [
        "ffprobe", "-v", "error",
        "-show_entries", "format_tags=creation_time:stream_tags=creation_time",
        "-of", "json", str(path),
    ]  # fmt: skip
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        raise ValueError("ffprobe is not installed; audio voice notes need it") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("ffprobe timed out") from None
    if done.returncode != 0:
        why = (done.stderr or "").strip().splitlines()
        raise RuntimeError(f"ffprobe could not read it ({why[-1] if why else 'no reason given'})")
    try:
        doc = json.loads(done.stdout or "{}")
    except ValueError:
        raise RuntimeError("ffprobe's answer was not JSON") from None
    tags = [(doc.get("format") or {}).get("tags") or {}]
    tags += [s.get("tags") or {} for s in doc.get("streams") or []]
    for tag in tags:
        value = str(tag.get("creation_time") or "").strip()
        if value:
            return value
    return ""


def audio_time(path: Path, zone: tzinfo | None, probe=None) -> tuple[datetime | None, str]:
    """``(aware UTC start time, how)`` of one recording; ``(None, why not)`` when
    neither the container's ``creation_time`` nor the file name gives one. The name's
    ``YYYYMMDD_HHMMSS`` is read only when the container has no usable time, and only
    in the day's ``zone`` (never guessed without one). ``probe`` stands in for
    :func:`probe_creation_time` (tests)."""
    raw = (probe or probe_creation_time)(path)
    meta_note = ""
    if raw:
        try:
            when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            when = None
        if when is None or when.tzinfo is None:
            meta_note = f"{AUDIO_TIME_META} {raw!r} has no readable UTC time"
        elif when < AUDIO_EARLIEST:
            meta_note = f"{AUDIO_TIME_META} {raw!r} is an unset clock"
        else:
            return when.astimezone(timezone.utc), AUDIO_TIME_META
    else:
        meta_note = f"no {AUDIO_TIME_META} in the file"
    stamp = NAME_STAMP.search(Path(path).stem)
    if stamp is None:
        return None, f"{meta_note} and no YYYYMMDD_HHMMSS in its name"
    try:
        local = datetime.strptime("".join(stamp.groups()), "%Y%m%d%H%M%S")
    except ValueError:
        return None, f"{meta_note} and {stamp.group(0)!r} in its name is not a date and time"
    if zone is None:
        return None, f"{meta_note}; its name's time needs the day's time zone (--time-zone)"
    return local.replace(tzinfo=zone).astimezone(timezone.utc), AUDIO_TIME_NAME


def load_audio_notes(
    files, track: Track | None, zone: tzinfo | None, probe=None
) -> tuple[list[VoiceNote], list[str]]:
    """``(notes, warnings)`` from the phone's voice-memo audio files. Each
    recording's time comes from :func:`audio_time`; its coordinates from the day's
    GPX ``track`` at that time. A recording with no time, or no track point within
    ``MATCH_MAX_GAP_S`` of it, places nothing and is left out, said in a warning.
    Raises ``ValueError`` when ffprobe is not installed."""
    notes, warnings = [], []
    for file in map(Path, files):
        label = f"voice note {file.name}"
        try:
            when, how = audio_time(file, zone, probe)
        except RuntimeError as exc:
            warnings.append(f"{label} left out: {exc}")
            continue
        if when is None:
            warnings.append(f"{label} left out: no recording time ({how})")
            continue
        stamp = when.strftime("%Y-%m-%dT%H:%M:%SZ")
        hit = track.match(when) if track else None
        if hit is None:
            warnings.append(
                f"{label} ({stamp}, from its {how}) left out: no GPX track point within "
                f"{MATCH_MAX_GAP_S // 60} min of it, so it has no coordinates and places nothing"
            )
            continue
        notes.append(VoiceNote(file.name, when, hit.lat, hit.lon))
    return sorted(notes, key=lambda n: (n.at, n.file)), warnings


def nearest_voice(notes: list[VoiceNote], utc: datetime) -> tuple[VoiceNote, float] | None:
    """The voice note recorded nearest ``utc`` within ``VOICE_MAX_GAP_S``, with its gap."""
    best = None
    for note in notes:
        gap = abs((note.at - utc).total_seconds())
        if gap <= VOICE_MAX_GAP_S and (best is None or gap < best[1]):
            best = (note, gap)
    return best


@dataclass
class Placement:
    """What :func:`place_photos` did, for the day's warnings."""

    by_track: list[str] = field(default_factory=list)
    by_voice: list[str] = field(default_factory=list)
    off_track: list[str] = field(default_factory=list)
    untimed: list[str] = field(default_factory=list)
    utc: dict = field(default_factory=dict)  # photo id -> aware UTC capture time

    def warnings(self, track: Track) -> list[str]:
        out = []
        if track:
            out.append(
                f"GPX track ({', '.join(track.files)}): {len(self.by_track)} photo(s) placed "
                "from it"
            )
            if self.off_track:
                out.append(
                    f"GPX track: {', '.join(self.off_track)} more than "
                    f"{MATCH_MAX_GAP_S // 60} min from any track point; the next source used"
                )
        if self.by_voice:
            out.append(f"{VOICE_FLAG}: {', '.join(self.by_voice)} placed by a voice note's time")
        if self.untimed:
            out.append(
                f"capture time: {', '.join(self.untimed)} not matched to the track or a voice "
                "note: no UTC time for them (no OffsetTimeOriginal; pass --time-zone)"
            )
        return out


def place_photos(photos, track: Track, voice: list[VoiceNote], zone, records: dict, bounds=None):
    """Apply sources 1 and 2 over what ``gps.resolve`` settled (source 3), in place:
    ``photo.gps``, ``photo.gps_source`` and the photo's ``gps.json`` record. Returns
    a :class:`Placement`. A track or voice fix outside the day's ``bounds`` is not
    used."""
    done = Placement()
    for photo in photos:
        record = records.setdefault(photo.id, {"file": photo.id})
        utc, how = photo_utc(photo, zone)
        record["time_utc"] = utc.isoformat() if utc else None
        record["time_from"] = how
        if utc is None:
            if track or voice:
                done.untimed.append(photo.id)
            continue
        done.utc[photo.id] = utc
        google = (record.get("source"), photo.gps) if photo.gps else None
        hit = track.match(utc) if track else None
        if hit is not None and not gp.inside((hit.lat, hit.lon), bounds):
            hit = None
        if hit is not None:
            photo.gps, photo.gps_source = (hit.lat, hit.lon), GPX
            record.update(lat=hit.lat, lon=hit.lon, source=GPX, read_at=None)
            record["track"] = {"how": hit.how, "gap_s": round(hit.gap_s, 1)}
            if google:
                record["note"] = f"the GPX track wins over the {google[0]} fix {google[1]}"
            done.by_track.append(photo.id)
            continue
        if track:
            done.off_track.append(photo.id)
        near = nearest_voice(voice, utc)
        if near is not None and not gp.inside((near[0].lat, near[0].lon), bounds):
            near = None
        if near is not None:
            note, gap = near
            photo.gps, photo.gps_source = (note.lat, note.lon), VOICE
            record.update(lat=note.lat, lon=note.lon, source=VOICE, read_at=None)
            record["voice_note"] = {"file": note.file, "gap_s": round(gap, 1)}
            record["flag"] = VOICE_FLAG
            if google:
                record["note"] = f"the voice note wins over the {google[0]} fix {google[1]}"
            done.by_voice.append(photo.id)
    return done
