"""A synthetic day to rehearse and drill on, when no copy of a real day is given.

It is shaped like a real day on the posting machine: a day reel request and its
phone clip in the local inbox, a privacy render with its receipt beside it, and the
site's trip list naming the trip. Its dates come from the clock it is given and its
time zone from the brand cadence; the trip and the words are plainly a rehearsal's.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

FIXTURE_SLUG = "rehearsal-trip"
FIXTURE_DAY = 3
FIXTURE_VIDEO_ID = "1-RehearsalDayReelClip0001"
FIXTURE_CAPTION = "A rehearsal day on the trail. #Rehearsal #DayReel"
#: The synthetic clip has no GPS tag, so its place comes (as a real GPS-less clip's does)
#: from a GPX track: one point at the clip's stated recording time, in County Donegal.
FIXTURE_CLIP_TIME = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
FIXTURE_GPX = (
    '<gpx version="1.1" creator="rehearsal" xmlns="http://www.topografix.com/GPX/1/1">'
    '<trk><trkseg><trkpt lat="54.95" lon="-8.36"><time>2026-01-01T12:00:00Z</time></trkpt>'
    "</trkseg></trk></gpx>\n"
)


@dataclass(frozen=True)
class FixtureDay:
    root: Path
    day_link: str
    render: Path
    recording_date: str


def _clip(path: Path, seconds: int = 4) -> None:
    """A small vertical H.264 clip with a quiet audio track (what a phone reel is)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y",
         "-f", "lavfi", "-i", f"testsrc2=size=1080x1920:rate=30:duration={seconds}",
         "-f", "lavfi", "-i", f"anoisesrc=amplitude=0.02:duration={seconds}",
         "-shortest", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-map_metadata", "-1", "-movflags", "+faststart", str(path)],
        check=True, capture_output=True, timeout=120,
    )  # fmt: skip


def build_fixture_day(root: Path, *, today: date, tz_name: str) -> FixtureDay:
    """Write a synthetic day under ``root`` (the rehearsal's data root)."""
    from ..day_reels import JOURNAL_SITE, REQUEST_SCHEMA
    from ..dispatch import PRIVACY_REQUIRED_CLASSES

    root = Path(root)
    recording = today - timedelta(days=1)
    start = recording - timedelta(days=FIXTURE_DAY - 1)
    link = f"{JOURNAL_SITE}/journeys/{FIXTURE_SLUG}/#day-{FIXTURE_DAY}"
    inbox = root / "home" / "day_reels" / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    request = {
        "schema": REQUEST_SCHEMA,
        "video_file_id": FIXTURE_VIDEO_ID,
        "caption": FIXTURE_CAPTION,
        "recording_date": recording.isoformat(),
        "journal_url": link,
    }
    (inbox / f"{FIXTURE_VIDEO_ID}.json").write_text(json.dumps(request, indent=2), encoding="utf-8")
    _clip(inbox / f"{FIXTURE_VIDEO_ID}.mp4")
    (root / "gpx").mkdir(parents=True, exist_ok=True)
    (root / "gpx" / "rehearsal.gpx").write_text(FIXTURE_GPX, encoding="utf-8")

    render_dir = root / "render"
    render = render_dir / "short_01.mp4"
    _clip(render)
    classes = {
        name: {"state": "verified", "reason": f"{name} model resolved and ran (rehearsal fixture)"}
        for name in PRIVACY_REQUIRED_CLASSES
    }
    receipt = {
        "request": f"local:{FIXTURE_VIDEO_ID}.json",
        "video_file_id": FIXTURE_VIDEO_ID,
        "evidence": {"masked_frames": 0, "face_detections": 0, "plate_detections": 0},
        "privacy_classes": classes,
    }
    (render_dir / "day_reel_receipt.json").write_text(
        json.dumps(receipt, indent=2), encoding="utf-8"
    )

    # The posting machine's credential files exist (placeholders: the fakes need no token).
    from ...cli.handlers.pub_status import _CREDENTIAL_FILENAMES

    credentials = root / "credentials"
    credentials.mkdir(parents=True, exist_ok=True)
    for name in set(_CREDENTIAL_FILENAMES.values()):
        (credentials / name).write_text("rehearsal fixture placeholder\n", encoding="utf-8")

    site = root / "site"
    site.mkdir(parents=True, exist_ok=True)
    trips = {
        "trips": [
            {
                "slug": FIXTURE_SLUG,
                "title": "Rehearsal trip",
                "country": "Ireland",
                "start": start.isoformat(),
                "days": 30,
                "timezone": tz_name,
                "finished": False,
            }  # fmt: skip
        ]
    }
    (site / "journal-trips.json").write_text(json.dumps(trips, indent=2), encoding="utf-8")
    return FixtureDay(root=root, day_link=link, render=render, recording_date=recording.isoformat())


def brand_now(now: datetime):
    """``(today in the brand's zone, the zone's name)`` from the brand cadence."""
    from ..day_reel_schedule import default_cadence

    tz = default_cadence().tz
    return now.astimezone(tz).date(), getattr(tz, "key", str(tz))


def simulate_photo_post(spool: Path, day_link: str, when: datetime) -> None:
    """Write the day's photo post, live at ``when``, into the rehearsal's COPY of the
    media bridge's spool (its own database, never the publishing queue), for a copy
    whose spool has none."""
    from ..queue import open_queue_db

    conn = open_queue_db(spool.parent)
    try:
        with conn:
            conn.execute(
                "INSERT INTO deliveries (project_name, short_index, platform, plan_hash, status, "
                "first_comment_text, published_at, created_at, updated_at) "
                "VALUES ('rehearsal-photo-post', 1, 'facebook', 'rehearsal', 'published', ?, ?, ?, ?)",
                (day_link, when.isoformat(), when.isoformat(), when.isoformat()),
            )
    finally:
        conn.close()
