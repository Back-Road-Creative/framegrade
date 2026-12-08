"""Issue #790: two day-reel gates a browser-posted, stills-made reel could not pass.

1. A photo post published from a browser never reaches the media bridge's spool, so
   ``photo_post_live_at`` finds no row and the reel waits for ever. A request's
   ``photo_post_at`` (the owner's word, with a UTC offset) books it instead, but only
   while the spool has no published row: a spool row always wins.
2. A ``photos reel`` render carries no GPS, so ``checked_place`` burned nothing even for
   "County Donegal". With no fix, a named county (or broader area) stands, said so on the
   outcome line; a town still needs a fix.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, time, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from gomoveshift.publishing import day_reel_schedule, day_reels
from gomoveshift.publishing.dispatch import PRIVACY_REQUIRED_CLASSES
from gomoveshift.publishing.queue import open_queue_db

DAY_19 = "https://gomoveshift.com/journeys/ireland-2026-11/#day-19"
CAPTION = "Day 19 on the coast. #Ireland"
UTC = timezone.utc
NOW = "2026-12-04T16:00:00+00:00"


@pytest.fixture(autouse=True)
def flag_without_a_font(monkeypatch):
    monkeypatch.setattr(day_reels, "check_flag", day_reels.flag_code)


@pytest.fixture(autouse=True)
def phone_clip_as_shot(monkeypatch):
    """The plumbing tests' phone clips are a few stand-in bytes, so the stabilise and
    grade step (tested on real clips in test_day_reel_picture.py) hands the clip on as
    shot, with a record saying so."""
    monkeypatch.setattr(
        day_reels, "prepare_phone_clip", lambda source, work: (source, {"stand_in": True})
    )


@pytest.fixture
def probe(monkeypatch):
    def run(cmd, **kw):
        stream = {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}
        return subprocess.CompletedProcess(
            cmd, 0, json.dumps({"format": {"duration": "21.0"}, "streams": [stream]}), ""
        )

    monkeypatch.setattr(subprocess, "run", run)


def _cadence():
    hours = (time(8), time(12), time(18))
    return SimpleNamespace(
        regions={"r0": SimpleNamespace(shorts_times=hours)}, tz=ZoneInfo("Europe/Dublin")
    )


class _Drive:
    def __init__(self, **requests):
        self.requests = requests
        self.downloads = []

    def list_requests(self):
        return sorted(self.requests)

    def read_request(self, name):
        return self.requests[name]

    def download(self, file_id, dest_dir):
        self.downloads.append(file_id)
        dest_dir.mkdir(parents=True, exist_ok=True)
        path = dest_dir / "reel.mp4"
        path.write_bytes(b"stills reel")
        return path


def _request(**over):
    doc = {
        "schema": day_reels.REQUEST_SCHEMA,
        "video_file_id": "ireland-2026-11-day19",
        "caption": CAPTION,
        "recording_date": "2026-12-04",
        "journal_url": DAY_19,
    }
    doc.update(over)
    return json.dumps(doc)


def _process(tmp_path, drive, *, live, **over):
    seen = []

    def render(source, output, mask, **shown):
        seen.append(shown)
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 1}

    kwargs = dict(
        state_dir=tmp_path / "state",
        storage_path=tmp_path / "queue",
        apply=True,
        now_utc=NOW,
        privacy_reporter=lambda: {
            name: {"state": "verified", "reason": "ran"} for name in PRIVACY_REQUIRED_CLASSES
        },
        renderer=render,
        location_check=lambda path: True,
        gpu_lock=day_reels.no_gpu_lock,
        journal_link=lambda d: DAY_19,
        trip_country_lookup=lambda link, d: "Ireland",
        photo_post_live=live,
        cadence=_cadence,
        place_check=lambda source, place: (place or "County Donegal", ""),
    )
    kwargs.update(over)
    return day_reels.process_requests(drive, **kwargs), seen


def _scheduled(tmp_path):
    conn = open_queue_db(tmp_path / "queue")
    try:
        return sorted({r[0] for r in conn.execute("SELECT scheduled_at FROM deliveries")})
    finally:
        conn.close()


def _no_spool_row(link):
    return None


# --- 1. photo_post_at -------------------------------------------------------------


def test_an_owner_stated_photo_post_time_books_the_reel_when_the_spool_has_no_row(tmp_path, probe):
    # Posted from a browser at 09:30 Dublin (UTC in December): reel no earlier than 12:30.
    drive = _Drive(r=_request(photo_post_at="2026-12-04T09:30:00+00:00"))
    outcomes, _ = _process(tmp_path, drive, live=_no_spool_row, now_utc="2026-12-04T10:00:00+00:00")
    assert [o.state for o in outcomes] == ["enqueued"], outcomes[0].reason
    assert _scheduled(tmp_path) == ["2026-12-04T18:00:00+00:00"]
    assert "owner-stated" in outcomes[0].reason
    assert "2026-12-04T09:30:00+00:00" in outcomes[0].reason


def test_the_owner_stated_time_is_compared_in_utc_whatever_its_offset(tmp_path, probe):
    # 14:30 at -05:00 is 19:30 UTC: the first slot 3 h later is the next morning's 08:00.
    drive = _Drive(r=_request(photo_post_at="2026-12-04T14:30:00-05:00"))
    outcomes, _ = _process(tmp_path, drive, live=_no_spool_row, now_utc="2026-12-04T20:00:00+00:00")
    assert outcomes[0].state == "enqueued", outcomes[0].reason
    assert _scheduled(tmp_path) == ["2026-12-05T08:00:00+00:00"]
    assert "2026-12-04T19:30:00+00:00" in outcomes[0].reason


def test_a_spool_row_always_wins_over_the_owner_stated_time(tmp_path, probe):
    spool = datetime(2026, 12, 4, 15, 30, tzinfo=UTC)  # the spool says 15:30
    drive = _Drive(r=_request(photo_post_at="2026-12-04T06:00:00+00:00"))
    outcomes, _ = _process(tmp_path, drive, live=lambda link: spool)
    assert outcomes[0].state == "enqueued", outcomes[0].reason
    # 15:30 + 3 h is 18:30, so tomorrow 08:00; the stated 06:00 would have given 12:00/18:00.
    assert _scheduled(tmp_path) == ["2026-12-05T08:00:00+00:00"]
    assert "owner-stated" not in outcomes[0].reason


def _basis(tmp_path):
    conn = open_queue_db(tmp_path / "queue")
    try:
        return conn.execute("SELECT basis FROM day_reel_slot_basis").fetchone()[0]
    finally:
        conn.close()


def test_an_unreadable_spool_is_not_replaced_by_the_owner_stated_time(tmp_path, probe):
    def unreadable(link):
        raise day_reel_schedule.PhotoPostUnknownError("GMS_PHOTO_POST_QUEUE_DB is not set")

    drive = _Drive(r=_request(photo_post_at="2026-12-04T06:00:00+00:00"))
    outcomes, seen = _process(tmp_path, drive, live=unreadable)
    # Rendered and queued; its slot waits, never booked on the stated time.
    assert outcomes[0].state == "enqueued" and "GMS_PHOTO_POST_QUEUE_DB" in outcomes[0].reason
    assert "its slot waits" in outcomes[0].reason and "owner-stated" not in outcomes[0].reason
    assert len(seen) == 1 and _basis(tmp_path) == "awaiting_photo_post"


def test_a_stated_time_still_in_the_future_queues_the_reel_and_its_slot_waits(tmp_path, probe):
    drive = _Drive(r=_request(photo_post_at="2026-12-04T17:00:00+00:00"))  # after NOW
    outcomes, seen = _process(tmp_path, drive, live=_no_spool_row)
    assert outcomes[0].state == "enqueued", outcomes[0].reason
    assert "its slot waits" in outcomes[0].reason and len(seen) == 1
    assert _basis(tmp_path) == "awaiting_photo_post"


@pytest.mark.parametrize(
    "stated, needle",
    [
        ("2026-12-04T09:30:00", "UTC offset"),  # naive: whose 09:30?
        ("this morning", "not an ISO-8601"),
        (1764840600, "not an ISO-8601"),
    ],
)
def test_a_bad_owner_stated_time_holds_the_reel_and_says_why(tmp_path, probe, stated, needle):
    drive = _Drive(r=_request(photo_post_at=stated))
    outcomes, seen = _process(tmp_path, drive, live=_no_spool_row)
    assert [o.state for o in outcomes] == ["held"], outcomes[0].reason
    assert "photo_post_at" in outcomes[0].reason and needle in outcomes[0].reason
    assert drive.downloads == [] and seen == [] and _scheduled(tmp_path) == []
    assert not (tmp_path / "state" / "requests").exists(), "held, never refused for good"


def test_with_neither_a_spool_row_nor_a_stated_time_the_reel_still_waits(tmp_path, probe):
    outcomes, _ = _process(tmp_path, _Drive(r=_request()), live=_no_spool_row)
    assert outcomes[0].state == "enqueued" and "its slot waits" in outcomes[0].reason
    assert "no published photo post links" in outcomes[0].reason
    assert _basis(tmp_path) == "awaiting_photo_post"


def test_a_bad_stated_time_is_refused_when_the_reel_is_dropped_not_an_hour_later(tmp_path):
    reel = tmp_path / "reel.mp4"
    reel.write_bytes(b"reel")
    kwargs = dict(
        reel_id="ireland-2026-11-day19",
        caption=CAPTION,
        recording_date="2026-12-04",
        journal_url=DAY_19,
    )
    with pytest.raises(ValueError, match="photo_post_at"):
        day_reels.drop_local_request(
            tmp_path / "inbox", reel, photo_post_at="2026-12-04T09:30:00", **kwargs
        )
    assert not (tmp_path / "inbox").exists()


# --- 2. place with no GPS ---------------------------------------------------------


def _hits(*rows):
    return lambda query: list(rows)


COUNTY = ("County Donegal", 54.9, -8.0, "boundary", "county")
STATE = ("Tennessee", 35.8, -86.4, "boundary", "state")
TOWN = ("Dungloe", 54.95, -8.36, "place", "town")
TOWNLAND = ("Meenmore", 54.96, -8.35, "place", "townland")
CITY_OF_SAME_NAME = ("Donegal", 54.65, -8.11, "place", "town")
COUNTY_OF_SAME_NAME = ("Donegal", 54.9, -8.0, "boundary", "county")


def _no_fix(path):
    return None


@pytest.mark.parametrize(
    "place, hits",
    [
        ("County Donegal", [COUNTY]),
        ("county donegal", [COUNTY, ("Donegal Bay", 54.5, -8.4, "natural", "bay")]),
        ("Tennessee", [STATE]),
        ("Sullivan County, Tennessee", [("Sullivan County", 36.5, -82.3, "boundary", "county")]),
    ],
)
def test_without_gps_a_named_county_or_broader_area_stands_and_says_so(place, hits):
    shown, note = day_reels._place_without_gps(place, f"place {place!r}", _hits(*hits))
    assert shown == place
    assert "no GPS" in note and "county or broader" in note


@pytest.mark.parametrize(
    "place, hits",
    [
        ("Dungloe", [TOWN]),  # a town needs a fix
        ("Meenmore", [TOWNLAND]),  # so does a townland
        ("Donegal", [CITY_OF_SAME_NAME, COUNTY_OF_SAME_NAME]),  # a town shares the name
        ("Dungloe, County Donegal", [TOWN, COUNTY]),  # a town, in its county
        ("Nowhere Special", []),  # the geocoder knows nothing: treated as a town
        ("Ireland", [("Ireland", 53.0, -8.0, "boundary", "country")]),  # never a bare country
    ],
)
def test_without_gps_a_town_or_unknown_place_is_not_burned_and_says_why(place, hits):
    shown, note = day_reels._place_without_gps(place, f"place {place!r}", _hits(*hits))
    assert shown == ""
    assert "no GPS" in note and repr(place) in note


def test_without_gps_a_failing_geocoder_burns_nothing():
    def down(query):
        raise RuntimeError("nominatim down")

    shown, note = day_reels._place_without_gps("County Donegal", "place 'County Donegal'", down)
    assert shown == "" and "no GPS" in note


def test_with_gps_the_request_place_is_checked_against_the_fix_as_before():
    # The fix is in Donegal: a county the request names that is not the clip's is replaced.
    shown, note = day_reels.checked_place(
        Path("reel.mp4"),
        "County Kerry",
        locate=lambda path: (54.95, -8.36),
        county_of=lambda lat, lon: {"county": "County Donegal", "state": ""},
        places_fn=_hits(("County Kerry", 52.1, -9.6, "boundary", "county")),
    )
    assert shown == "County Donegal" and "not at the clip" in note
    assert "county or broader" not in note


def test_the_gpx_county_is_burned_and_named_on_the_outcome(tmp_path, probe, monkeypatch):
    from gomoveshift.pipeline import forward_geocode, gopro_gps

    monkeypatch.setattr(gopro_gps, "extract_location_coords", _no_fix)
    monkeypatch.setattr(forward_geocode, "forward_geocode_place_hits", _hits(COUNTY))
    gpx = tmp_path / "gpx"
    gpx.mkdir()
    (gpx / "d.gpx").write_text(
        '<gpx version="1.1" creator="t" xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>'
        '<trkpt lat="54.9" lon="-8.0"><time>2026-12-04T10:00:00Z</time></trkpt>'
        "</trkseg></trk></gpx>",
        encoding="utf-8",
    )
    when = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)

    def place_check(source, place):
        return day_reels.checked_place(
            source,
            place,
            gpx_dir=gpx,
            clip_time=lambda p: when,
            county_of=lambda lat, lon: {"county": "County Donegal", "state": ""},
        )

    live = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
    drive = _Drive(r=_request(place="County Donegal"))
    outcomes, seen = _process(tmp_path, drive, live=lambda link: live, place_check=place_check)
    assert outcomes[0].state == "enqueued", outcomes[0].reason
    assert seen[0]["place"] == "County Donegal"
    assert "GPX 0s" in outcomes[0].reason


# --- 3. the request fields reach the inbox ----------------------------------------


def test_a_local_drop_carries_place_at_and_the_stated_photo_post_time(tmp_path):
    reel = tmp_path / "reel.mp4"
    reel.write_bytes(b"reel")
    path = day_reels.drop_local_request(
        tmp_path / "inbox",
        reel,
        reel_id="ireland-2026-11-day19",
        caption=CAPTION,
        recording_date="2026-12-04",
        journal_url=DAY_19,
        place="County Donegal",
        at="2026-12-04T19:00:00+00:00",
        photo_post_at="2026-12-04T09:30:00-05:00",
    )
    doc = json.loads(path.read_text())
    assert doc["place"] == "County Donegal" and doc["at"] == "2026-12-04T19:00:00+00:00"
    request = day_reels.parse_request(path.name, path.read_text())
    assert request.photo_post_at == "2026-12-04T14:30:00+00:00", "stored as UTC"
    assert request.place == "County Donegal"


def test_journal_day_hands_place_at_and_photo_post_at_to_day_reels(tmp_path, monkeypatch):
    from gomoveshift.cli.handlers import day_reels as dr_cli
    from gomoveshift.cli.handlers import journal_day as jd
    from gomoveshift.journal_day import build

    out = tmp_path / "out"
    out.mkdir()
    (out / "captions.json").write_text(json.dumps({"instagram": {"caption": "Day 19."}}))
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"reel")
    inbox = tmp_path / "inbox"
    monkeypatch.setattr(dr_cli, "local_inbox_dir", lambda: inbox)
    args = SimpleNamespace(
        trip="ireland-2026-11",
        day=19,
        reel_video=video,
        reel_title=None,
        recording_date="2026-12-04",
        no_used_ledger=True,
        reel_place="County Donegal",
        reel_at="2026-12-04T19:00:00+00:00",
        reel_photo_post_at="2026-12-04T09:30:00+00:00",
    )
    from tests._reel_preview_helpers import preview_reel

    preview_reel(args, out)  # the hand-over needs the finished reel previewed
    assert jd._hand_over_reel(build, args, out) == 0
    doc = json.loads((inbox / "ireland-2026-11-day19.json").read_text())
    assert doc["place"] == "County Donegal"
    assert doc["at"] == "2026-12-04T19:00:00+00:00"
    assert doc["photo_post_at"] == "2026-12-04T09:30:00+00:00"


def test_journal_day_parser_takes_the_reel_place_time_and_photo_post_time(tmp_path):
    from gomoveshift.cli.parser import _build_parser

    a = _build_parser().parse_args(
        [
            "journal-day",
            str(tmp_path),
            "--notes",
            "n.txt",
            "--reel-place",
            "County Donegal",
            "--reel-at",
            "2026-12-04T19:00:00+00:00",
            "--reel-photo-post-at",
            "2026-12-04T09:30:00+00:00",
        ]
    )
    assert a.reel_place == "County Donegal"
    assert a.reel_at == "2026-12-04T19:00:00+00:00"
    assert a.reel_photo_post_at == "2026-12-04T09:30:00+00:00"
    b = _build_parser().parse_args(["journal-day", str(tmp_path), "--notes", "n.txt"])
    assert b.reel_place is None and b.reel_at is None and b.reel_photo_post_at is None
