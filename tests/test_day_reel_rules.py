"""The owner's day-reel rules, each enforced in code (publishing/day_reels.py,
publishing/day_reel_schedule.py, journal_day/build.py):

R11/R2  a reel posts about 3 h after its day's photo post went live, at a brand
        calendar slot, never "now"; it renders and queues at once, and only its slot
        waits while that time is unknown.
R19     a reel never waits behind a backlog render's GPU lock (CPU route).
R6      the place burned on a reel is checked against the clip's GPS (county default).
R26     every reel opens with its Day N card; no card switch, no day-less link.
R4      no country, no flag (never Ireland's by default).
R15     the Instagram caption carries the bio line (Facebook and YouTube never do); a
        long caption loses body, never that line.
R10     a request that names no platforms goes to all three (it may name a subset:
        test_day_reel_platforms.py).
"""

from __future__ import annotations

import importlib
import json
import shutil
import subprocess
from datetime import datetime, time, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from gomoveshift.publishing import day_reels
from gomoveshift.publishing.dispatch import PRIVACY_REQUIRED_CLASSES
from gomoveshift.publishing.queue import enqueue, open_queue_db


class _OnUse:
    """A module imported on first use, so each rule's test passes or fails on its own."""

    def __init__(self, name):
        self._name = name

    def __getattr__(self, attr):
        return getattr(importlib.import_module(self._name), attr)


day_reel_schedule = _OnUse("gomoveshift.publishing.day_reel_schedule")
day_reel_cpu = _OnUse("gomoveshift.publishing.day_reel_cpu")

DAY_10 = "https://gomoveshift.com/journeys/ireland-2026-11/#day-10"
DAY_1 = "https://gomoveshift.com/journeys/ireland-2026-11/#day-1"
CAPTION = "Up on Peakeen Ridge. #Ireland #CountyCork"
UTC = timezone.utc


#: The real flag check; the autouse fixture below swaps it for the font-free code lookup.
_REAL_CHECK_FLAG = day_reels.check_flag


@pytest.fixture(autouse=True)
def flag_without_a_font(monkeypatch):
    """The plumbing tests need no flag picture: the flag is the country's code. A test that
    draws a real flag puts :func:`day_reels.check_flag` back."""
    monkeypatch.setattr(day_reels, "check_flag", day_reels.flag_code)


@pytest.fixture(autouse=True)
def phone_clip_as_shot(monkeypatch):
    """The plumbing tests' phone clips are a few stand-in bytes, so the stabilise and
    grade step (tested on real clips in test_day_reel_picture.py) hands the clip on as
    shot, with a record saying so."""
    monkeypatch.setattr(
        day_reels, "prepare_phone_clip", lambda source, work: (source, {"stand_in": True})
    )


def _cadence(zone="Europe/Dublin", *regions):
    regions = regions or ((time(8), time(12)), (time(12), time(18)))
    return SimpleNamespace(
        regions={f"r{i}": SimpleNamespace(shorts_times=hours) for i, hours in enumerate(regions)},
        tz=ZoneInfo(zone),
    )


# --- R11 / R2: when the reel posts -------------------------------------------------


def _photo_queue(tmp_path, rows):
    """A media-bridge style spool: one Facebook photo post per (comment, status, published)."""
    conn = open_queue_db(tmp_path)
    for i, (comment, status, published) in enumerate(rows):
        row = enqueue(
            conn, f"media-bridge-{i}", 0, "facebook", f"{i:064x}", first_comment_text=comment
        )
        conn.execute(
            "UPDATE deliveries SET status=?, published_at=? WHERE id=?", (status, published, row)
        )
    conn.commit()
    conn.close()
    return tmp_path / "social_queue.sqlite3"


def test_the_photo_post_time_is_read_from_its_facebook_row_by_day_link(tmp_path):
    db = _photo_queue(
        tmp_path,
        [
            (DAY_1 + "0", "published", "2026-11-25T09:00:00+00:00"),  # #day-10 is not #day-1
            (DAY_1, "pending", None),
            (f"Day 1 in full: {DAY_1}", "published", "2026-11-25T14:05:00+00:00"),
            (DAY_1, "published", "2026-11-25T14:00:00+00:00"),
        ],
    )
    got = day_reel_schedule.photo_post_live_at(DAY_1, db)
    assert got == datetime(2026, 11, 25, 14, 0, tzinfo=UTC)
    assert day_reel_schedule.photo_post_live_at(DAY_10, db) == datetime(2026, 11, 25, 9, tzinfo=UTC)
    other = "https://gomoveshift.com/journeys/ireland-2026-11/#day-2"
    assert day_reel_schedule.photo_post_live_at(other, db) is None, "not live: the reel waits"


def test_an_unconfigured_or_missing_photo_queue_is_never_guessed(tmp_path, monkeypatch):
    monkeypatch.delenv(day_reel_schedule.PHOTO_POST_QUEUE_ENV, raising=False)
    with pytest.raises(day_reel_schedule.PhotoPostUnknownError, match="not set"):
        day_reel_schedule.photo_post_live_at(DAY_10)
    monkeypatch.setenv(day_reel_schedule.PHOTO_POST_QUEUE_ENV, str(tmp_path / "absent.sqlite3"))
    with pytest.raises(day_reel_schedule.PhotoPostUnknownError, match="does not exist"):
        day_reel_schedule.photo_post_live_at(DAY_10)


def test_the_slot_is_the_first_brand_shorts_hour_after_photo_post_plus_three_hours():
    cadence = _cadence()
    live = datetime(2026, 11, 25, 9, 30, tzinfo=UTC)  # Dublin is UTC in November
    now = datetime(2026, 11, 25, 9, 31, tzinfo=UTC)
    assert day_reel_schedule.reel_slot(live, now, cadence) == datetime(2026, 11, 25, 18, tzinfo=UTC)
    live = datetime(2026, 11, 25, 9, 0, tzinfo=UTC)  # exactly 12:00: that slot
    assert day_reel_schedule.reel_slot(live, now, cadence) == datetime(2026, 11, 25, 12, tzinfo=UTC)
    late = datetime(2026, 11, 25, 19, 0, tzinfo=UTC)  # past the last slot: tomorrow 08:00
    assert day_reel_schedule.reel_slot(live, late, cadence) == datetime(2026, 11, 26, 8, tzinfo=UTC)
    asked = datetime(2026, 11, 27, 13, tzinfo=UTC)  # a later "at" is a floor, still slotted
    assert day_reel_schedule.reel_slot(live, now, cadence, asked) == datetime(
        2026, 11, 27, 18, tzinfo=UTC
    )


def test_the_slot_follows_the_cadence_zone_not_a_fixed_one():
    live = datetime(2026, 7, 1, 0, 0, tzinfo=UTC)
    now = datetime(2026, 7, 1, 0, 0, tzinfo=UTC)
    ny = day_reel_schedule.reel_slot(live, now, _cadence("America/New_York", (time(8),)))
    tokyo = day_reel_schedule.reel_slot(live, now, _cadence("Asia/Tokyo", (time(8),)))
    assert ny == datetime(2026, 7, 1, 12, tzinfo=UTC)  # 08:00 EDT
    assert tokyo == datetime(2026, 7, 1, 23, tzinfo=UTC)  # 08:00 JST on 2 July


def test_the_packaged_brand_cadence_gives_slots_in_its_own_zone():
    from seo_manager.core.profile import load_cadence

    from gomoveshift.publishing.brand_policy import brand_dir

    cadence = load_cadence(brand_dir("gomoveshift") / "brand.yaml")
    hours, zone = day_reel_schedule.slot_hours(cadence)
    assert hours and zone == cadence.tz
    slot = day_reel_schedule.next_slot(datetime(2026, 11, 25, 12, tzinfo=UTC), cadence)
    assert slot.astimezone(cadence.tz).time() in hours


def test_a_cadence_with_no_shorts_hours_names_no_slot():
    with pytest.raises(day_reel_schedule.NoReelSlotError):
        day_reel_schedule.next_slot(datetime.now(UTC), _cadence("UTC", ()))


def _verified():
    return {name: {"state": "verified", "reason": "ran"} for name in PRIVACY_REQUIRED_CLASSES}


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
        path.write_bytes(b"phone reel")
        return path


def _request(**over):
    doc = {
        "schema": day_reels.REQUEST_SCHEMA,
        "video_file_id": "1-XmsePdmWUzVZ5EVTXZbzet",
        "caption": CAPTION,
        "recording_date": "2026-11-25",
        "journal_url": DAY_10,
    }
    doc.update(over)
    return json.dumps(doc)


@pytest.fixture
def probe(monkeypatch):
    def run(cmd, **kw):
        stream = {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920}
        return subprocess.CompletedProcess(
            cmd, 0, json.dumps({"format": {"duration": "21.0"}, "streams": [stream]}), ""
        )

    monkeypatch.setattr(subprocess, "run", run)


def _process(tmp_path, drive, *, live, now="2026-11-25T10:00:00+00:00", **over):
    seen = []

    def render(source, output, mask, **shown):
        seen.append(shown)
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 1}

    kwargs = dict(
        state_dir=tmp_path / "state",
        storage_path=tmp_path / "queue",
        apply=True,
        now_utc=now,
        privacy_reporter=_verified,
        renderer=render,
        location_check=lambda path: True,
        gpu_lock=day_reels.no_gpu_lock,
        journal_link=lambda d: DAY_10,
        trip_country_lookup=lambda link, d: "Ireland",
        photo_post_live=live,
        cadence=lambda: _cadence(),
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


def test_a_reel_is_queued_at_a_slot_three_hours_after_its_photo_post_never_now(tmp_path, probe):
    live = datetime(2026, 11, 25, 9, 30, tzinfo=UTC)
    outcomes, _ = _process(tmp_path, _Drive(r=_request()), live=lambda link: live)
    assert [o.state for o in outcomes] == ["enqueued"], outcomes[0].reason
    assert _scheduled(tmp_path) == ["2026-11-25T18:00:00+00:00"]
    assert "for 2026-11-25T18:00:00+00:00" in outcomes[0].reason


def test_a_drive_request_at_is_only_a_floor_and_still_waits_for_its_slot(tmp_path, probe):
    live = datetime(2026, 11, 25, 6, 0, tzinfo=UTC)
    drive = _Drive(r=_request(at="2026-11-25T10:05:00+00:00"))
    outcomes, _ = _process(tmp_path, drive, live=lambda link: live)
    assert outcomes[0].state == "enqueued"
    assert _scheduled(tmp_path) == ["2026-11-25T12:00:00+00:00"], "a slot, not the raw 'at'"


def _book(tmp_path, now, live):
    """One ``dispatch-queue`` booking step (``queue_time.book_day_reels``)."""
    from gomoveshift.publishing import queue_time

    conn = open_queue_db(tmp_path / "queue")
    try:
        find = day_reel_schedule.booking_slot_finder(photo_live=live, cadence=lambda: _cadence())
        lines = queue_time.book_day_reels(conn, now, find)
        alerts = queue_time.alerts(conn, now=now, prune=False)
        return lines, alerts
    finally:
        conn.close()


@pytest.mark.parametrize(
    "live, needle",
    [
        (lambda link: None, "no published photo post links"),
        (
            lambda link: (_ for _ in ()).throw(day_reel_schedule.PhotoPostUnknownError("not set")),
            "not set",
        ),
    ],
)
def test_a_reel_renders_and_queues_before_its_photo_post_and_only_its_slot_waits(
    tmp_path, probe, live, needle
):
    from gomoveshift.publishing import day_reel_gate, queue_time

    drive = _Drive(r=_request())
    outcomes, seen = _process(tmp_path, drive, live=live)
    assert [o.state for o in outcomes] == ["enqueued"], outcomes[0].reason
    assert needle in outcomes[0].reason and "its slot waits" in outcomes[0].reason
    assert drive.downloads and len(seen) == 1  # rendered now, so the day's approval covers it
    conn = open_queue_db(tmp_path / "queue")
    try:
        [reel] = day_reel_gate.pending(conn, now="2026-11-25T10:00:00+00:00")
        assert reel["slot_at"] is None and reel["slot_waits_for_photo_post"] is True
        # The owner's approval is asked now, with the day; only the slot waits.
        assert "waiting for your approval" in reel["hold_reason"]
        unknown = queue_time.alerts(conn, now="2026-11-25T10:00:00+00:00", prune=False)
        assert {a["kind"] for a in unknown} == (
            {queue_time.PHOTO_POST_UNKNOWN, queue_time.QUEUED_UNAPPROVED}
            if needle == "not set"
            else {queue_time.QUEUED_UNAPPROVED}
        )
    finally:
        conn.close()
    # Still not live an hour on: nothing moves. Once live, the booking step sets its slot.
    assert _book(tmp_path, "2026-11-25T11:05:00+00:00", lambda link: None)[0] == []
    assert _scheduled(tmp_path) == ["2026-11-25T18:00:00+00:00"]  # a placeholder only
    lines, alerts = _book(
        tmp_path, "2026-11-25T16:05:00+00:00", lambda link: datetime(2026, 11, 25, 16, tzinfo=UTC)
    )
    assert lines and "booked" in lines[0]
    assert _scheduled(tmp_path) == ["2026-11-26T08:00:00+00:00"]  # 16:00 + 3 h, next slot
    assert queue_time.PHOTO_POST_UNKNOWN not in {a["kind"] for a in alerts}


def test_a_reel_whose_photo_post_is_a_day_late_raises_one_alert(tmp_path, probe):
    from gomoveshift.publishing import queue_time

    _process(tmp_path, _Drive(r=_request()), live=lambda link: None)
    assert _book(tmp_path, "2026-11-25T20:05:00+00:00", lambda link: None)[0] == []
    lines, alerts = _book(tmp_path, "2026-11-26T11:05:00+00:00", lambda link: None)
    assert len(lines) == 1 and "still not live" in lines[0]
    assert [a["kind"] for a in alerts if a["kind"] == queue_time.PHOTO_POST_WAITING] == [
        queue_time.PHOTO_POST_WAITING
    ]
    # Once a day: the next pass says nothing new; the photo post going live clears it.
    assert _book(tmp_path, "2026-11-26T12:05:00+00:00", lambda link: None)[0] == []
    _, alerts = _book(
        tmp_path, "2026-11-26T13:05:00+00:00", lambda link: datetime(2026, 11, 26, 13, tzinfo=UTC)
    )
    assert queue_time.PHOTO_POST_WAITING not in {a["kind"] for a in alerts}


def test_an_unreadable_cadence_holds_the_reel_rather_than_post_it_now(tmp_path, probe):
    def broken():
        raise RuntimeError("CADENCE_SOURCE_UNREADABLE")

    live = datetime(2026, 11, 25, 6, tzinfo=UTC)
    outcomes, _ = _process(tmp_path, _Drive(r=_request()), live=lambda link: live, cadence=broken)
    assert outcomes[0].state == "held" and "no calendar slot" in outcomes[0].reason
    assert _scheduled(tmp_path) == []


# --- R19: never wait behind a backlog render's GPU lock ---------------------------


def test_the_cpu_route_hides_the_gpu_from_its_child_and_returns_its_evidence(tmp_path, monkeypatch):
    seen = {}

    def run(argv, env=None, **kw):
        seen.update(argv=argv, env=env, timeout=kw.get("timeout"))
        job = json.loads(argv[-1])
        Path(job["result"]).write_text(json.dumps({"evidence": {"masked_frames": 2}}))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    got = day_reels.render_on_cpu(
        tmp_path / "in.mp4", tmp_path / "out.mp4", tmp_path / "m.mkv", title="Day 10"
    )
    assert got == {"masked_frames": 2, "render_device": "cpu"}
    assert seen["argv"][1:3] == ["-m", "gomoveshift.publishing.day_reel_cpu"]
    assert json.loads(seen["argv"][-1])["shown"] == {"title": "Day 10"}
    assert seen["env"]["CUDA_VISIBLE_DEVICES"] == "" and seen["env"]["REDACTCAM_ALLOW_CPU"] == "1"
    assert seen["timeout"] == day_reels.CPU_RENDER_TIMEOUT_S


@pytest.mark.parametrize(
    "rc, answer, held",
    [(3, {"error": "ValueError: cabin coverage failed"}, False), (1, {}, True), (-9, {}, True)],
)
def test_a_cpu_render_that_failed_refuses_and_one_that_could_not_run_holds(
    tmp_path, monkeypatch, rc, answer, held
):
    def run(argv, **kw):
        Path(json.loads(argv[-1])["result"]).write_text(json.dumps(answer))
        return subprocess.CompletedProcess(argv, rc, "", "Killed")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError) as caught:
        day_reels.render_on_cpu(tmp_path / "in.mp4", tmp_path / "out.mp4", tmp_path / "m.mkv")
    assert isinstance(caught.value, day_reels.CpuRouteError) == held


def test_a_cpu_render_that_times_out_holds(tmp_path, monkeypatch):
    def run(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(day_reels.CpuRouteError, match="did not finish"):
        day_reels.render_on_cpu(tmp_path / "in.mp4", tmp_path / "out.mp4", tmp_path / "m.mkv")


def test_the_cpu_child_runs_the_default_renderer_and_reports(tmp_path, monkeypatch):
    def render(source, output, mask, **shown):
        if shown.get("title") == "boom":
            raise ValueError("cabin coverage failed")
        return {"title_card": shown["title"]}

    monkeypatch.setattr(day_reels, "_default_renderer", render)
    result = tmp_path / "r.json"
    job = dict(source="s", output="o", mask="m", result=str(result))
    assert day_reel_cpu.main(["x", json.dumps({**job, "shown": {"title": "Day 3"}})]) == 0
    assert json.loads(result.read_text()) == {"evidence": {"title_card": "Day 3"}}
    assert day_reel_cpu.main(["x", json.dumps({**job, "shown": {"title": "boom"}})]) == 3
    assert "cabin" in json.loads(result.read_text())["error"]


def test_a_busy_gpu_lock_never_holds_a_reel(tmp_path, probe):
    def busy():
        raise day_reels.GpuLockBusyError("held by the backlog render")

    used = []

    def cpu(source, output, mask, **shown):
        used.append("cpu")
        output.write_bytes(b"blurred on the cpu")
        return {"render_device": "cpu"}

    live = datetime(2026, 11, 25, 6, tzinfo=UTC)
    outcomes, gpu_calls = _process(
        tmp_path, _Drive(r=_request()), live=lambda link: live, gpu_lock=busy, cpu_renderer=cpu
    )
    assert [o.state for o in outcomes] == ["enqueued"] and used == ["cpu"] and gpu_calls == []


# --- R6: the place on screen matches the clip ------------------------------------


def _hits(*rows):
    return lambda query: list(rows)


AT = (55.1300, -8.3000)
DUNGLOE_HIT = ("Dungloe", 55.1310, -8.3010, "place", "town")  # ~0.13 km away
FAR_HIT = ("Dungloe", 55.3000, -8.3000, "place", "town")  # ~19 km away
DONEGAL = {"county": "County Donegal", "state": "", "country": "Ireland"}


@pytest.mark.parametrize(
    "place, hits, expected, noted",
    [
        ("Dungloe", [DUNGLOE_HIT], "Dungloe", False),  # a town at the clip stands
        ("Dungloe", [FAR_HIT], "County Donegal", True),  # 19 km off: the county
        ("Glenveagh", [], "County Donegal", True),  # no such town near: the county
        ("county donegal", [], "county donegal", False),  # the clip's own county stands
        ("Ireland", [DUNGLOE_HIT], "County Donegal", True),  # never a bare country
        ("", [], "County Donegal", True),  # none named: the county by default
    ],
)
def test_the_place_is_checked_against_the_clips_gps_defaulting_to_the_county(
    place, hits, expected, noted
):
    shown, note = day_reels.checked_place(
        Path("reel.mp4"),
        place,
        locate=lambda path: AT,
        county_of=lambda lat, lon: DONEGAL,
        places_fn=_hits(*hits),
    )
    assert shown == expected
    assert bool(note) == noted


def test_no_gps_and_no_gpx_refuses_and_no_county_burns_no_place_and_says_so():
    with pytest.raises(day_reels.PlaceNotFoundError, match="no GPS"):
        day_reels.checked_place(Path("r.mp4"), "Dungloe", locate=lambda path: None)

    def failed(lat, lon):
        raise RuntimeError("nominatim down")

    def no_geocoder(query):
        raise RuntimeError("nominatim down")

    shown, note = day_reels.checked_place(
        Path("r.mp4"), "Dungloe", locate=lambda p: AT, county_of=failed, places_fn=no_geocoder
    )
    assert shown == "" and "no county" in note


def test_the_checked_place_is_what_gets_burned_and_the_change_is_on_the_outcome(tmp_path, probe):
    live = datetime(2026, 11, 25, 6, tzinfo=UTC)
    checks = []

    def check(source, place):
        checks.append(place)
        return "County Donegal", f"place {place!r} not at the clip; the county shown"

    outcomes, seen = _process(
        tmp_path, _Drive(r=_request(place="Dungloe")), live=lambda link: live, place_check=check
    )
    assert checks == ["Dungloe"] and seen[0]["place"] == "County Donegal"
    assert "not at the clip" in outcomes[0].reason


def test_the_default_place_check_reads_the_downloaded_clip():
    import inspect

    assert inspect.signature(day_reels.process_requests).parameters["place_check"].default is None
    assert "checked_place" in inspect.getsource(day_reels.process_requests)


# --- R26: Day N card always, journal comment always ------------------------------


def test_every_reel_names_its_day_and_the_card_cannot_be_turned_off(tmp_path, probe):
    with pytest.raises(ValueError, match="title_card"):
        day_reels.parse_request("r.json", _request(title_card=False))
    with pytest.raises(ValueError, match="day-N"):
        day_reels.parse_request(
            "r.json", _request(journal_url="https://gomoveshift.com/journeys/ireland-2026-11/")
        )
    request = day_reels.parse_request("r.json", _request())
    assert day_reels.title_card_text(request, DAY_10) == "Wed 25 Nov 2026"
    with pytest.raises(ValueError, match="names no day"):
        day_reels.title_card_text(request, "https://gomoveshift.com/journeys/x/")


def test_a_local_drop_never_writes_a_card_switch(tmp_path):
    reel = tmp_path / "reel.mp4"
    reel.write_bytes(b"reel")
    with pytest.raises(ValueError, match="title_card"):
        day_reels.drop_local_request(
            tmp_path / "inbox",
            reel,
            reel_id="ireland-2026-11-day10",
            caption=CAPTION,
            recording_date="2026-11-25",
            journal_url=DAY_10,
            title_card="",
        )
    assert not (tmp_path / "inbox").exists()


# --- R4: no country, no flag -----------------------------------------------------


def test_a_reel_with_no_country_is_refused_never_given_a_default_flag(tmp_path, probe):
    assert "movie=" not in day_reels.title_card_filter("Day 10")
    assert day_reels.flag_code(None) is None and day_reels.flag_code("Ireland") == "IE"
    live = datetime(2026, 11, 25, 6, tzinfo=UTC)
    outcomes, seen = _process(
        tmp_path,
        _Drive(r=_request()),
        live=lambda link: live,
        trip_country_lookup=lambda link, d: None,
    )
    assert [o.state for o in outcomes] == ["refused"] and "flag" in outcomes[0].reason
    assert seen == []  # the pre-render gate (every reel carries its country's flag)


def test_the_flag_comes_from_the_country_itself_for_any_country():
    """No country is listed in the day-reel code: the flag is the country's ISO code looked up
    in the stored flag pictures, so a trip anywhere gets its own flag (owner: no hardcoded
    places), and every country the shared table knows has one."""
    from gomoveshift.journal_day.regions import COUNTRIES

    assert not hasattr(day_reels, "FLAGS"), "a per-country flag table is back"
    for code, name in COUNTRIES.items():
        assert day_reels.flag_code(name) == code
    missing = [c for c in COUNTRIES if not (day_reels.FLAGS_DIR / f"{c}.png").is_file()]
    assert not missing, f"no stored flag for {missing}"
    assert day_reels.flag_code(None) is None and day_reels.flag_code("  ") is None


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")
def test_a_reel_from_any_country_burns_that_countrys_flag(tmp_path, monkeypatch):
    from PIL import Image

    monkeypatch.setattr(day_reels, "check_flag", _REAL_CHECK_FLAG)

    src, out, frame = tmp_path / "in.mp4", tmp_path / "out.mp4", tmp_path / "f.png"
    blue = ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi"]
    subprocess.run(
        [*blue, "-i", "color=c=blue:s=360x640:d=2", "-pix_fmt", "yuv420p", str(src)], check=True
    )
    day_reels.burn_site_text(src, out, "Day 2", country="Japan")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-ss", "1", "-i", str(out), "-frames:v", "1",
         str(frame)],
        check=True,
    )  # fmt: skip
    with Image.open(frame) as image:
        rgb = image.convert("RGB")
        top = round(640 * 0.26)
        centre = rgb.getpixel((180, top + 38))
        field = rgb.getpixel((180 - 32, top + 38))
    assert centre[0] > 150 and centre[2] < 110, f"no red disc at the flag's centre: {centre}"
    assert min(field) > 190, f"no white field beside it: {field}"


def test_a_country_whose_flag_cannot_be_drawn_holds_the_reel(tmp_path, probe, monkeypatch):
    monkeypatch.setattr(day_reels, "check_flag", _REAL_CHECK_FLAG)
    monkeypatch.setattr(day_reels, "FLAGS_DIR", tmp_path / "no-flags")
    live = datetime(2026, 11, 25, 6, tzinfo=UTC)
    outcomes, seen = _process(tmp_path, _Drive(r=_request(country="Japan")), live=lambda link: live)
    assert outcomes[0].state == "held" and "flag" in outcomes[0].reason
    assert seen == [], "nothing rendered without its flag"


def test_the_flag_never_needs_a_font_or_text_shaping(tmp_path, monkeypatch):
    """Guard (2026-12-04): #774 drew the flag from a colour emoji font, the posting host had
    none, and the Day 19 reel was held with no flag. The flag is a stored picture now: with no
    font anywhere, no raqm and every font load failing, the Irish tricolour still draws."""
    from PIL import Image, ImageFont, features

    monkeypatch.setattr(day_reels, "check_flag", _REAL_CHECK_FLAG)
    monkeypatch.setenv("GMS_EMOJI_FONT", str(tmp_path / "no-such-font.ttf"))
    monkeypatch.setattr(features, "check", lambda name: False if name == "raqm" else True)

    def no_fonts(*args, **kwargs):
        raise AssertionError("the flag reached for a font")

    monkeypatch.setattr(ImageFont, "truetype", no_fonts)
    assert day_reels.flag_render_problem() is None
    path = day_reels.draw_flag("Ireland", tmp_path)
    assert path is not None and path.name == "flag-IE.png"
    with Image.open(path) as image:
        rgb = image.convert("RGB")
        w, h = rgb.size
        green, white, orange = (rgb.getpixel((x, h // 2)) for x in (w // 6, w // 2, 5 * w // 6))
    assert green[1] > 130 and green[0] < 80, f"no green band: {green}"
    assert min(white) > 230, f"no white band: {white}"
    assert orange[0] > 230 and orange[2] < 90, f"no orange band: {orange}"
    assert day_reels.check_flag("ZZ") is None, "a code with no flag gets no flag"


# --- R15: the bio line on every Instagram reel caption, and only there -----------


def test_the_bio_line_is_added_when_missing_and_kept_where_it_is():
    assert day_reels.reel_caption(CAPTION) == f"{CAPTION}\n\n{day_reels.BIO_LINE}"
    journal = f"Body.\n\n{day_reels.BIO_LINE}\n\n#Ireland"
    assert day_reels.reel_caption(journal) == journal
    assert day_reels.parse_request("r.json", _request()).caption == CAPTION, "owner's words"


def _payloads(tmp_path):
    (ledger,) = (tmp_path / "state" / "requests").glob("*.json")
    sidecar = json.loads(ledger.read_text())["sidecar"]
    return json.loads(Path(sidecar).read_text())["shorts"][0]["payloads"]


@pytest.mark.parametrize(
    "caption",
    [CAPTION, "Body of the day.\n\nFull story at the link in our bio.\n\n#Ireland #CountyCork"],
)
def test_only_instagram_gets_the_bio_line(tmp_path, probe, caption):
    """R15: Facebook has the journal link as its first comment and YouTube has no bio
    link, so neither text may carry the line; Instagram's always does."""
    live = datetime(2026, 11, 25, 6, tzinfo=UTC)
    outcomes, _ = _process(tmp_path, _Drive(r=_request(caption=caption)), live=lambda link: live)
    assert [o.state for o in outcomes] == ["enqueued"], outcomes[0].reason
    payloads = _payloads(tmp_path)
    assert day_reels.BIO_LINE in payloads["instagram"]["caption"]
    assert "#Ireland" in payloads["instagram"]["caption"]
    for text in (payloads["facebook"]["description"], payloads["youtube"]["description"]):
        assert day_reels.BIO_LINE not in text and "link in our bio" not in text
        assert "#Ireland" in text, "only the bio line goes, never the words or hashtags"
    assert payloads["facebook"]["description"] == day_reels.without_bio(caption)


def test_a_long_caption_is_cut_for_instagram_only(tmp_path, probe):
    caption = ("word " * 438).strip()
    assert len(caption) <= day_reels.MAX_CAPTION_CHARS
    assert len(f"{caption}\n\n{day_reels.BIO_LINE}") > day_reels.MAX_CAPTION_CHARS
    live = datetime(2026, 11, 25, 6, tzinfo=UTC)
    _process(tmp_path, _Drive(r=_request(caption=caption)), live=lambda link: live)
    payloads = _payloads(tmp_path)
    instagram = payloads["instagram"]["caption"]
    assert len(instagram) <= day_reels.MAX_CAPTION_CHARS
    assert instagram.endswith(f"\u2026\n\n{day_reels.BIO_LINE}"), "body cut, bio line whole"
    assert payloads["facebook"]["description"] == caption, "Facebook keeps every word"
    assert payloads["youtube"]["description"].startswith(caption)


def test_a_long_caption_loses_body_words_never_the_bio_line_or_hashtags():
    tags = "#Ireland #CountyDonegal"
    long = ("word " * 600).strip() + f"\n\n{day_reels.BIO_LINE}\n\n{tags}"
    fitted = day_reels.reel_caption(long)
    assert len(fitted) <= day_reels.MAX_CAPTION_CHARS
    assert fitted.endswith(f"{day_reels.BIO_LINE}\n\n{tags}")
    assert "…" in fitted and fitted.startswith("word word")
    bare = day_reels.reel_caption("word " * 500)
    assert len(bare) <= day_reels.MAX_CAPTION_CHARS and bare.endswith(day_reels.BIO_LINE)


@pytest.mark.parametrize("sep", ["\n\n", " "])
def test_a_long_caption_without_the_bio_line_keeps_its_hashtags(sep):
    """The common case: the owner's words end with hashtags and carry no bio line. The cut
    shortens the words only; the hashtags and the Instagram bio line are kept whole."""
    tags = "#Ireland #CountyDonegal #WildAtlanticWay"
    long = ("word " * 600).strip() + sep + tags
    fitted = day_reels.reel_caption(long)
    assert len(fitted) <= day_reels.MAX_CAPTION_CHARS
    assert fitted.endswith(f"\u2026{sep}{tags}\n\n{day_reels.BIO_LINE}"), fitted[-120:]
    assert fitted.startswith("word word")


def test_the_journal_build_cuts_the_body_not_the_bio_line(tmp_path):
    from gomoveshift.journal_day import build

    tags = "#Ireland #CountyCork"
    caption = ("x " * 1500).strip() + f"\n\nFull story at the link in our bio.\n\n{tags}"
    assert caption[:2200].count("Full story") == 0, "the old cut dropped the line"
    fitted = day_reels.reel_caption(caption)
    assert fitted.endswith(f"Full story at the link in our bio.\n\n{tags}")
    assert build.REEL_SCHEMA == day_reels.REQUEST_SCHEMA


# --- R10: no platforms field = all three ----------------------------------------


def test_a_request_needs_no_platforms_and_then_goes_to_all_three(tmp_path):
    request = day_reels.parse_request("r.json", _request())
    assert request.platforms == day_reels.PLATFORMS
    for bad in ([], "junk"):
        with pytest.raises(ValueError, match="platforms"):
            day_reels.parse_request("r.json", _request(platforms=bad))


def test_the_local_drop_names_no_platforms(tmp_path):
    reel = tmp_path / "reel.mp4"
    reel.write_bytes(b"reel")
    path = day_reels.drop_local_request(
        tmp_path / "inbox",
        reel,
        reel_id="ireland-2026-11-day10",
        caption=CAPTION,
        recording_date="2026-11-25",
        journal_url=DAY_10,
    )
    assert "platforms" not in json.loads(path.read_text())
