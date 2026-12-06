"""Day reels from Drive (publishing/day_reels.py): request -> privacy blur -> queue."""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
from datetime import datetime, time, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from _quote_helpers import quote_source

from gomoveshift.pipeline import reel_audio
from gomoveshift import reel_safe_zone
from gomoveshift.publishing import day_reels
from gomoveshift.publishing.dispatch import PRIVACY_REQUIRED_CLASSES
from gomoveshift.publishing.queue import open_queue_db

# The real one, kept before the autouse fixture swaps in a fake ffprobe.
_REAL_RUN = subprocess.run


#: The real flag check; the autouse fixture below swaps it for the font-free code lookup.
_REAL_CHECK_FLAG = day_reels.check_flag


@pytest.fixture(autouse=True)
def flag_without_a_font(monkeypatch):
    """The plumbing tests need no flag picture: the flag is the country's code. A test that
    draws a real flag puts :func:`day_reels.check_flag` back."""
    monkeypatch.setattr(day_reels, "check_flag", day_reels.flag_code)


CAPTION = "Up on Peakeen Ridge, Sheep's Head. #Ireland #CountyCork #WestCork #SheepsHead"
#: What Instagram gets: the caption with the bio line (R15). Facebook and YouTube
#: get the caption alone.
POSTED = CAPTION + "\n\n" + day_reels.BIO_LINE
VIDEO_ID = "1-XmsePdmWUzVZ5EVTXZbzet"
#: The day's photo post went live at 18:30 UTC; the reel may post from 21:30.
PHOTO_LIVE = datetime(2026, 11, 25, 18, 30, tzinfo=timezone.utc)
#: A brand cadence in a zone other than New York: nothing assumes one.
CADENCE = SimpleNamespace(
    regions={
        "a": SimpleNamespace(shorts_times=(time(8, 0), time(12, 0))),
        "b": SimpleNamespace(shorts_times=(time(12, 0), time(18, 0))),
    },
    tz=ZoneInfo("Europe/Dublin"),
)
#: 23:00 UTC is past 21:30 and the 18:00 slot, so the next slot is 08:00 Dublin.
NEXT_SLOT = "2026-11-26T08:00:00+00:00"


def _request(**over):
    doc = {
        "schema": day_reels.REQUEST_SCHEMA,
        "video_file_id": VIDEO_ID,
        "caption": CAPTION,
        "recording_date": "2026-11-25",
    }
    doc.update(over)
    return json.dumps(doc)


def _verified(**over):
    classes = {
        name: {"state": "verified", "reason": f"{name} model resolved and ran"}
        for name in PRIVACY_REQUIRED_CLASSES
    }
    for name, state in over.items():
        classes[name] = {"state": state, "reason": "model missing"}
    return lambda: classes


class FakeDrive:
    def __init__(self, requests):
        self.requests = dict(requests)
        self.downloads = []

    def list_requests(self):
        return sorted(self.requests)

    def read_request(self, name):
        return self.requests[name]

    def download(self, file_id, dest_dir):
        self.downloads.append(file_id)
        dest_dir.mkdir(parents=True, exist_ok=True)
        path = dest_dir / "20261125_121049.mp4"
        path.write_bytes(b"phone reel with gps tags")
        return path


def _renderer(calls):
    def render(source, output, mask, title="", **_shown):
        calls.append((Path(source), Path(output), Path(mask)))
        render.titles.append(title)
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 12, "face_detections": 3, "plate_detections": 1}

    render.titles = []
    return render


PROBE = {"width": 1080, "height": 1920, "duration": "21.0"}


@pytest.fixture(autouse=True)
def _fake_ffprobe(monkeypatch):
    probe = dict(PROBE)

    def run(cmd, **kw):
        stream = {"codec_type": "video", "codec_name": "h264"}
        stream.update(width=probe["width"], height=probe["height"])
        body = json.dumps({"format": {"duration": probe["duration"]}, "streams": [stream]})
        return subprocess.CompletedProcess(cmd, 0, body, "")

    monkeypatch.setattr(subprocess, "run", run)
    return probe


@pytest.fixture(autouse=True)
def phone_clip_as_shot(monkeypatch):
    """The plumbing tests' phone clips are a few stand-in bytes, so the stabilise and
    grade step (tested on real clips in test_day_reel_picture.py) hands the clip on as
    shot, with a record saying so."""
    monkeypatch.setattr(
        day_reels, "prepare_phone_clip", lambda source, work: (source, {"stand_in": True})
    )


def _run(
    tmp_path,
    drive,
    *,
    privacy=None,
    renderer=None,
    apply=True,
    location_free=True,
    journal_link=lambda recording_date: DAY_10,
    now_utc="2026-11-25T23:00:00+00:00",
    trip_country=lambda journal_url, recording_date: "Ireland",
    photo_post_live=lambda link: PHOTO_LIVE,
    place_check=lambda source, place: (place or "County Donegal", ""),
    gpu_lock=day_reels.no_gpu_lock,
    **extra,
):
    calls = []
    outcomes = day_reels.process_requests(
        drive,
        state_dir=tmp_path / "state",
        storage_path=tmp_path / "queue",
        apply=apply,
        now_utc=now_utc,
        privacy_reporter=privacy or _verified(),
        renderer=renderer or _renderer(calls),
        location_check=lambda path: location_free,
        gpu_lock=gpu_lock,
        journal_link=journal_link,
        trip_country_lookup=trip_country,
        photo_post_live=photo_post_live,
        cadence=lambda: CADENCE,
        place_check=place_check,
        **extra,
    )
    return outcomes, calls


def _rows(tmp_path):
    conn = open_queue_db(tmp_path / "queue")
    try:
        return conn.execute(
            "SELECT platform, project_name, scheduled_at, sidecar_path FROM deliveries "
            "ORDER BY platform"
        ).fetchall()
    finally:
        conn.close()


# --- request parsing -------------------------------------------------------


def test_parse_request_accepts_a_valid_request():
    request = day_reels.parse_request("day10.json", _request())
    assert request.video_file_id == VIDEO_ID
    assert request.caption == CAPTION
    assert request.at is None


@pytest.mark.parametrize(
    "over, needle",
    [
        ({"schema": "other/v1"}, "schema"),
        ({"video_file_id": "../../etc"}, "video_file_id"),
        ({"video_file_id": "--config=x"}, "video_file_id"),
        ({"caption": ""}, "caption"),
        ({"caption": "x" * 2201}, "caption"),
        ({"recording_date": "25/11/2026"}, "recording_date"),
        ({"journal_url": "https://gomoveshift.com/journeys/ireland-2026-11/"}, "day-N"),
        ({"title_card": False}, "title_card"),
        ({"journal_url": "http://gomoveshift.com/x"}, "journal_url"),
        ({"journal_url": "https://evil.example/gomoveshift.com/"}, "journal_url"),
        ({"at": "2026-11-25T10:00:00"}, "at"),
    ],
)
def test_parse_request_refuses_bad_fields(over, needle):
    with pytest.raises(ValueError, match=needle):
        day_reels.parse_request("day10.json", _request(**over))


def test_parse_request_refuses_non_json():
    with pytest.raises(ValueError, match="JSON"):
        day_reels.parse_request("day10.json", "not json")


# --- processing ------------------------------------------------------------


def test_verified_render_enqueues_blurred_reel_with_exact_caption(tmp_path):
    drive = FakeDrive({"day10.json": _request()})
    outcomes, calls = _run(tmp_path, drive)

    assert [o.state for o in outcomes] == ["enqueued"]
    assert len(calls) == 1
    rows = _rows(tmp_path)
    assert [r[0] for r in rows] == ["facebook", "instagram", "youtube"]
    assert {r[1] for r in rows} == {f"day-reel-{VIDEO_ID}"}
    assert rows[0][2] == NEXT_SLOT, "a calendar slot after the photo post, never 'now'"

    sidecar = json.loads(Path(rows[0][3]).read_text())
    record = sidecar["shorts"][0]
    assert record["payloads"]["instagram"] == {"caption": POSTED}
    assert record["payloads"]["facebook"] == {"description": CAPTION}
    # The queued media is the blurred render, never the downloaded original.
    assert Path(record["media"]["path"]) == calls[0][1]
    assert Path(record["media"]["path"]).read_bytes() == b"blurred reel"
    assert not calls[0][0].exists(), "downloaded original is deleted after the render"

    attestation = json.loads(
        (Path(rows[0][3]).parent / "day_asset_privacy_attestation.json").read_text()
    )
    assert {c["state"] for c in attestation["classes"].values()} == {"verified"}


def test_an_unverified_privacy_class_never_holds_a_reel(tmp_path):
    """Blur is off (owner, 2026-12-05): no class can be verified, and no reel waits for it."""
    drive = FakeDrive({"day10.json": _request()})
    outcomes, calls = _run(tmp_path, drive, privacy=_verified(vehicle_occupants="inconclusive"))

    assert [o.state for o in outcomes] == ["enqueued"]
    assert drive.downloads != [] and calls != []


def test_failed_privacy_render_is_refused_and_never_queued(tmp_path):
    def failing(source, output, mask, title="", **_shown):
        raise ValueError("vehicle cabin coverage could not be verified")

    drive = FakeDrive({"day10.json": _request()})
    outcomes, _ = _run(tmp_path, drive, renderer=failing)

    assert [o.state for o in outcomes] == ["refused"]
    assert "cabin" in outcomes[0].reason
    assert _rows(tmp_path) == []
    again, calls = _run(tmp_path, drive)
    assert [o.state for o in again] == ["done"] and calls == []


def test_location_metadata_left_in_render_is_refused(tmp_path):
    drive = FakeDrive({"day10.json": _request()})
    outcomes, _ = _run(tmp_path, drive, location_free=False)
    assert [o.state for o in outcomes] == ["refused"]
    assert "location" in outcomes[0].reason
    assert _rows(tmp_path) == []


def test_invalid_request_is_refused_once(tmp_path):
    drive = FakeDrive({"bad.json": _request(title_card=False)})
    outcomes, calls = _run(tmp_path, drive)
    assert [o.state for o in outcomes] == ["refused"]
    assert drive.downloads == [] and calls == []


def test_a_handled_request_is_never_processed_twice(tmp_path):
    drive = FakeDrive({"day10.json": _request()})
    _run(tmp_path, drive)
    outcomes, calls = _run(tmp_path, drive)
    assert [o.state for o in outcomes] == ["done"]
    assert calls == [] and drive.downloads == [VIDEO_ID]
    assert len(_rows(tmp_path)) == 3


def test_dry_run_reads_requests_but_downloads_and_writes_nothing(tmp_path):
    drive = FakeDrive({"day10.json": _request()})
    outcomes, calls = _run(tmp_path, drive, apply=False)
    assert [o.state for o in outcomes] == ["would-process"]
    assert drive.downloads == [] and calls == []
    assert not (tmp_path / "state").exists()


def _busy():
    raise day_reels.GpuLockBusyError("held by the backlog render")


def test_a_busy_gpu_renders_the_reel_on_the_cpu_instead_of_waiting(tmp_path):
    gpu, cpu = [], []
    drive = FakeDrive({"day10.json": _request()})
    outcomes, _ = _run(
        tmp_path,
        drive,
        renderer=_renderer(gpu),
        gpu_lock=_busy,
        cpu_renderer=_renderer(cpu),
    )
    assert [o.state for o in outcomes] == ["enqueued"], outcomes[0].reason
    assert "rendered on the CPU" in outcomes[0].reason
    assert gpu == [] and len(cpu) == 1, "the backlog render keeps the GPU"
    assert [r[0] for r in _rows(tmp_path)] == ["facebook", "instagram", "youtube"]


def test_a_cpu_route_that_cannot_run_holds_the_reel_for_the_next_run(tmp_path):
    def broken(source, output, mask, **shown):
        raise day_reels.CpuRouteError("GPU busy and the CPU render did not finish")

    drive = FakeDrive({"day10.json": _request()})
    outcomes, _ = _run(tmp_path, drive, gpu_lock=_busy, cpu_renderer=broken)
    assert [o.state for o in outcomes] == ["held"] and "CPU" in outcomes[0].reason
    assert _rows(tmp_path) == []
    again, calls = _run(tmp_path, drive)
    assert [o.state for o in again] == ["enqueued"] and len(calls) == 1


# --- rclone reader -----------------------------------------------------------


def test_rclone_drive_is_read_only_and_keeps_the_token_out_of_argv(tmp_path):
    seen = []

    def runner(argv, **kwargs):
        seen.append((argv, kwargs["env"]))
        if argv[1] == "lsjson":
            out = json.dumps(
                [
                    {"Name": "day10.json", "IsDir": False},
                    {"Name": "notes.txt", "IsDir": False},
                    {"Name": "old", "IsDir": True},
                ]
            )
        elif argv[1] == "cat":
            out = _request()
        else:
            Path(argv[-1]).mkdir(parents=True, exist_ok=True)
            (Path(argv[-1]) / "clip.mp4").write_bytes(b"x")
            out = ""
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    reply = json.dumps({"secret": "t"})
    drive = day_reels.RcloneDrive(folder_id="FOLDER123", token=reply, runner=runner)
    assert drive.list_requests() == ["day10.json"]
    assert "caption" in drive.read_request("day10.json")
    path = drive.download(VIDEO_ID, tmp_path / "dl")
    assert path.name == "clip.mp4"

    for argv, env in seen:
        assert all("secret" not in part for part in argv)
        assert env["RCLONE_CONFIG_GMSDAYREELS_SCOPE"] == "drive.readonly"
        assert env["RCLONE_CONFIG_GMSDAYREELS_ROOT_FOLDER_ID"] == "FOLDER123"
    assert seen[-1][0][1:4] == ["backend", "copyid", "gmsdayreels:"]


def test_authorize_token_is_parsed_from_rclone_output():
    out = (
        "Paste the following into your remote machine --->\n"
        '{"access_token":"a","refresh_token":"r"}\n'
        "<---End paste\n"
    )
    assert day_reels.parse_authorize_output(out) == '{"access_token":"a","refresh_token":"r"}'
    with pytest.raises(ValueError):
        day_reels.parse_authorize_output("no token here")


def test_authorize_token_is_unwrapped_from_rclone_base64_reply():
    # rclone v1.60 answers a base64 config blob with a base64 (URL-safe, unpadded)
    # {"token": "<token JSON>"} -- captured from a real run against a fake token server.
    inner = '{"access_token":"FAKEACCESS","token_type":"Bearer","refresh_token":"FAKEREFRESH"}'
    wrapped = base64.urlsafe_b64encode(json.dumps({"token": inner}).encode()).decode().rstrip("=")
    out = f"Paste the following into your remote machine --->\n{wrapped}\n<---End paste\n"
    assert day_reels.parse_authorize_output(out) == inner
    junk = base64.urlsafe_b64encode(b"[1, 2]").decode()
    with pytest.raises(ValueError) as caught:
        day_reels.parse_authorize_output(
            f"Paste the following into your remote machine --->\n{junk}\n<---End paste"
        )
    assert junk not in str(caught.value)


# --- YouTube Shorts ----------------------------------------------------------


def _record(tmp_path):
    sidecar = Path(_rows(tmp_path)[0][3])
    return json.loads(sidecar.read_text())["shorts"][0]


def test_every_reel_also_goes_to_youtube_as_a_short(tmp_path):
    drive = FakeDrive({"day10.json": _request(journal_url=DAY_10)})
    outcomes, calls = _run(tmp_path, drive)

    assert [o.state for o in outcomes] == ["enqueued"]
    assert "youtube" in outcomes[0].reason
    youtube = _record(tmp_path)["payloads"]["youtube"]
    assert youtube["title"] == "Wed 25 Nov 2026: Up on Peakeen Ridge, Sheep's Head."
    assert youtube["description"] == (CAPTION + f"\n\nRead the full day: {DAY_10}\n\n#Shorts")
    assert youtube["tags"] == ["Ireland", "CountyCork", "WestCork", "SheepsHead"]
    # The YouTube upload guard admits only canonical short names.
    assert calls[0][1].name == "short_01.mp4"
    # Facebook keeps the caption byte for byte; Instagram adds the bio line.
    record = _record(tmp_path)
    assert record["payloads"]["instagram"] == {"caption": POSTED}
    assert record["payloads"]["facebook"] == {"description": CAPTION}


@pytest.mark.parametrize(
    "probe, needle",
    [({"width": 1920, "height": 1080}, "landscape"), ({"duration": "181.0"}, "180s")],
)
def test_a_reel_that_is_not_a_short_is_refused_not_queued_without_youtube(
    tmp_path, _fake_ffprobe, probe, needle
):
    _fake_ffprobe.update(probe)
    drive = FakeDrive({"day10.json": _request()})
    outcomes, _ = _run(tmp_path, drive)
    assert [o.state for o in outcomes] == ["refused"]
    assert needle in outcomes[0].reason and "YouTube" in outcomes[0].reason
    assert _rows(tmp_path) == []


def test_youtube_title_is_the_first_line_without_hashtags():
    assert day_reels.youtube_title("Cliffs at <Slieve League> #Donegal", "2026-12-01") == (
        "Cliffs at Slieve League"
    )
    assert day_reels.youtube_title("#Ireland #Donegal", "2026-12-01") == (
        "GoMoveShift day reel, 01 Dec 2026"
    )
    long = day_reels.youtube_title("word " * 40, "2026-12-01")
    assert len(long) <= 100 and long.endswith("\u2026")


def test_youtube_description_keeps_an_existing_shorts_tag_once():
    text = day_reels.youtube_description("Rain on the Gap #Shorts", DAY_10)
    assert text == f"Rain on the Gap #Shorts\n\nRead the full day: {DAY_10}"


@pytest.mark.parametrize("link", [None, "", "  "])
def test_youtube_description_refuses_a_missing_journal_link(link):
    with pytest.raises(ValueError, match="journal day link"):
        day_reels.youtube_description(CAPTION, link)


def test_the_queued_short_passes_the_youtube_upload_gates(tmp_path):
    """What the drain checks before ``videos.insert``: the filename guard and
    the final-text review (a GPS-less Short has none to refuse)."""
    import re

    from gomoveshift.config import DriveConfig
    from gomoveshift.publishing.plan_io import load_publish_plan
    from gomoveshift.publishing.youtube_adapter import short_review_refusal

    drive = FakeDrive({"day10.json": _request()})
    _run(tmp_path, drive)
    youtube_row = [r for r in _rows(tmp_path) if r[0] == "youtube"][0]
    record = load_publish_plan(Path(youtube_row[3])).shorts[0]

    assert re.match(DriveConfig().youtube_upload_filename_pattern, Path(record.media.path).name)
    assert short_review_refusal(record) is None
    # the day leads the YouTube title (``day_reel_title``: never a bare place)
    assert record.payloads.youtube.title == "Wed 25 Nov 2026: Up on Peakeen Ridge, Sheep's Head."


# --- Journal day link --------------------------------------------------------

TRIPS = json.dumps(
    {
        "trips": [
            {
                "slug": "ireland-2026-11",
                "title": "Ireland",
                "start": "2026-11-16",
                "days": 46,
                "timezone": "Europe/Dublin",
                "finished": False,
            }
        ]
    }
)
DAY_10 = "https://gomoveshift.com/journeys/ireland-2026-11/#day-10"


@pytest.mark.parametrize(
    "recording_date, expected",
    [
        ("2026-11-25", DAY_10),
        ("2026-11-16", "https://gomoveshift.com/journeys/ireland-2026-11/#day-1"),
        ("2026-12-31", "https://gomoveshift.com/journeys/ireland-2026-11/#day-46"),
        ("2026-11-15", None),
        ("2027-01-01", None),
        ("25/11/2026", None),
    ],
)
def test_journal_day_link_numbers_days_from_the_trip_start(recording_date, expected):
    assert day_reels.journal_day_link(TRIPS, recording_date) == expected


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        json.dumps({"trips": "x"}),
        json.dumps({"trips": [{"slug": "Bad Slug", "start": "2026-11-16", "days": 46}]}),
        json.dumps({"trips": [{"slug": "a", "start": "2026-13-01", "days": 46}]}),
        json.dumps({"trips": [{"slug": "a", "start": "2026-11-16", "days": "46"}]}),
        json.dumps({"trips": [{"slug": "a", "start": "2026-11-16", "days": True}]}),
    ],
)
def test_journal_day_link_is_none_for_a_bad_trip_list(text):
    assert day_reels.journal_day_link(text, "2026-11-25") is None


def test_journal_day_link_is_none_when_two_trips_claim_the_day():
    trips = json.loads(TRIPS)["trips"]
    both = json.dumps({"trips": trips + [{**trips[0], "slug": "other-trip"}]})
    assert day_reels.journal_day_link(both, "2026-11-25") is None


def test_unreachable_trip_list_gives_no_link(monkeypatch):
    class Refusing:
        def open(self, *args, **kwargs):
            raise OSError("no route to host")

    monkeypatch.setattr(day_reels.urllib.request, "build_opener", lambda *h: Refusing())
    assert day_reels.fetch_journal_trips() is None
    with pytest.raises(day_reels.JournalLinkMissingError, match="fetching .* failed .*no route"):
        day_reels.lookup_journal_link("2026-11-25")


@pytest.mark.parametrize(
    "trips, needle",
    [
        ("not json", "malformed"),
        (json.dumps({"trips": "x"}), "malformed"),
        (TRIPS.replace("2026-11-16", "2027-01-01"), "no trip in the site's trip list covers"),
        (
            json.dumps({"trips": json.loads(TRIPS)["trips"] * 2}),
            "2 trips in the site's trip list overlap",
        ),
    ],
)
def test_a_missing_link_says_why(monkeypatch, trips, needle):
    monkeypatch.setattr(day_reels, "_fetch_trips", lambda: (trips, ""))
    with pytest.raises(day_reels.JournalLinkMissingError, match=needle):
        day_reels.lookup_journal_link("2026-11-25")


def test_a_short_without_a_journal_url_links_its_journal_day(tmp_path):
    asked = []

    def link(recording_date):
        asked.append(recording_date)
        return DAY_10

    outcomes, _ = _run(tmp_path, FakeDrive({"day10.json": _request()}), journal_link=link)
    assert [o.state for o in outcomes] == ["enqueued"]
    assert asked == ["2026-11-25"]
    youtube = _record(tmp_path)["payloads"]["youtube"]
    assert f"Read the full day: {DAY_10}" in youtube["description"]
    # Instagram's caption is the owner's words and the bio line (Facebook's has no bio line).
    assert _record(tmp_path)["payloads"]["instagram"] == {"caption": POSTED}


def test_the_request_journal_url_wins_over_the_lookup(tmp_path):
    own = "https://gomoveshift.com/journeys/ireland-2026-11/#day-9"

    def link(recording_date):
        raise AssertionError("the lookup must not run when the request names a page")

    drive = FakeDrive({"day10.json": _request(journal_url=own)})
    _run(tmp_path, drive, journal_link=link)
    assert f"Read the full day: {own}" in _record(tmp_path)["payloads"]["youtube"]["description"]


def _incidents():
    from gomoveshift.health.store import default_data_root, default_incidents_dir, load_all

    rows, _bad = load_all(default_incidents_dir(default_data_root()))
    return [r for r in rows if r["kind"] == day_reels.LINK_HOLD_KIND]


def test_a_reel_without_a_journal_day_is_held_not_queued(tmp_path):
    """The journal day goes up first, then the post links to it: no link, no post."""
    drive = FakeDrive({"day10.json": _request()})
    outcomes, calls = _run(tmp_path, drive, journal_link=lambda recording_date: None)

    assert [o.state for o in outcomes] == ["held"]
    assert "no journal day link for 2026-11-25" in outcomes[0].reason
    assert _rows(tmp_path) == []
    assert drive.downloads == [] and calls == [], "held before the download and render"
    assert not (tmp_path / "state" / "requests").exists(), "no ledger: the next run retries"
    assert _incidents() == []


def test_a_held_reel_is_queued_once_its_journal_day_is_live(tmp_path):
    drive = FakeDrive({"day10.json": _request()})
    _run(tmp_path, drive, journal_link=lambda recording_date: None)
    outcomes, calls = _run(tmp_path, drive, now_utc="2026-11-26T02:00:00+00:00")

    assert [o.state for o in outcomes] == ["enqueued"] and len(calls) == 1
    assert f"Read the full day: {DAY_10}" in _record(tmp_path)["payloads"]["youtube"]["description"]
    assert not list((tmp_path / "state" / "held_for_link").glob("*.json"))


def test_a_reel_held_over_a_day_raises_one_incident(tmp_path):
    def no_link_fn(recording_date):
        raise day_reels.JournalLinkMissingError("fetching the site's trip list failed (HTTP 503)")

    drive = FakeDrive({"day10.json": _request()})
    no_link = dict(journal_link=no_link_fn)
    _run(tmp_path, drive, now_utc="2026-11-25T23:00:00+00:00", **no_link)
    _run(tmp_path, drive, now_utc="2026-11-26T22:00:00+00:00", **no_link)
    assert _incidents() == [], "under 24 h: no incident yet"

    outcomes, _ = _run(tmp_path, drive, now_utc="2026-11-26T23:00:00+00:00", **no_link)
    _run(tmp_path, drive, now_utc="2026-11-27T00:00:00+00:00", **no_link)
    assert [o.state for o in outcomes] == ["held"]
    assert "health incident raised" in outcomes[0].reason
    (row,) = _incidents()
    assert row["request"] == "day10.json" and row["recording_date"] == "2026-11-25"
    assert row["detected_at"] == "2026-11-25T23:00:00+00:00" and not row["resolved_at"]
    assert "day10.json" in row["detail"] and "2026-11-25" in row["detail"]
    # A site problem reads apart from a missing trip.
    assert "HTTP 503" in row["detail"] and "HTTP 503" in outcomes[0].reason

    # Once the journal day is live the reel is queued and the incident closes.
    again, _ = _run(tmp_path, drive, now_utc="2026-11-27T01:00:00+00:00")
    assert [o.state for o in again] == ["enqueued"]
    assert _incidents()[0]["resolved_at"]


def test_a_queue_refusal_is_recorded_and_later_requests_still_run(tmp_path, monkeypatch):
    real = day_reels.enqueue_from_plan_sidecar
    seen = []

    def enqueue(conn, sidecar_path, **route):
        seen.append(sidecar_path)
        if len(seen) == 1:
            raise day_reels.DeliveryPlanConflictError("an ACTIVE delivery already exists")
        return real(conn, sidecar_path, **route)

    monkeypatch.setattr(day_reels, "enqueue_from_plan_sidecar", enqueue)
    drive = FakeDrive(
        {
            "day10.json": _request(),
            "day11.json": _request(
                video_file_id="2-OtherClipIdForDay11xx", recording_date="2026-11-26"
            ),
        }
    )
    outcomes, _ = _run(tmp_path, drive)
    assert [(o.name, o.state) for o in outcomes] == [
        ("day10.json", "refused"),
        ("day11.json", "enqueued"),
    ]
    assert "queue refused the reel" in outcomes[0].reason
    # Recorded, so the next hourly run does not retry it.
    again, _ = _run(tmp_path, drive)
    assert [o.state for o in again] == ["done", "done"]


def test_a_second_reel_of_the_same_footage_is_refused_not_queued(tmp_path):
    # Two Drive files, one render (the fake renderer writes the same bytes):
    # the same content under a second day-reel project name is refused.
    other = _request(video_file_id="2-OtherClipIdForDay11xx", recording_date="2026-11-26")
    drive = FakeDrive({"day10.json": _request(), "day11.json": other})
    outcomes, _ = _run(tmp_path, drive)
    assert [(o.name, o.state) for o in outcomes] == [
        ("day10.json", "enqueued"),
        ("day11.json", "refused"),
    ]
    assert "duplicate_content" in outcomes[1].reason
    assert {row["project_name"] for row in _rows(tmp_path)} == {f"day-reel-{VIDEO_ID}"}


EMPTY = "{}"
OWN = ("own-client.apps.googleusercontent.com", "own-client-value")


def _rclone(stdout="[]", rc=0, stderr="", seen=None):
    def runner(argv, **kwargs):
        if seen is not None:
            seen.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, rc, stdout=stdout, stderr=stderr)

    return runner


def test_rclone_drive_uses_the_pipelines_own_google_client_outside_argv():
    seen = []
    drive = day_reels.RcloneDrive(
        folder_id="FOLDER123",
        token=EMPTY,
        client_id=OWN[0],
        client_secret=OWN[1],
        runner=_rclone(seen=seen),
    )
    drive.list_requests()
    argv, kwargs = seen[0]
    assert kwargs["env"]["RCLONE_CONFIG_GMSDAYREELS_CLIENT_ID"] == OWN[0]
    assert kwargs["env"]["RCLONE_CONFIG_GMSDAYREELS_CLIENT_SECRET"] == OWN[1]
    assert all(OWN[1] not in part for part in argv)


def test_an_old_sign_in_without_a_client_keeps_rclones_default(monkeypatch):
    monkeypatch.delenv("RCLONE_CONFIG_GMSDAYREELS_CLIENT_ID", raising=False)
    seen = []
    day_reels.RcloneDrive(
        folder_id="FOLDER123", token=EMPTY, runner=_rclone(seen=seen)
    ).list_requests()
    assert "RCLONE_CONFIG_GMSDAYREELS_CLIENT_ID" not in seen[0][1]["env"]


def test_listing_and_reading_give_up_fast():
    seen = []
    drive = day_reels.RcloneDrive(folder_id="FOLDER123", token=EMPTY, runner=_rclone(seen=seen))
    drive.list_requests()
    drive.read_request("day10.json")
    for argv, kwargs in seen:
        assert kwargs["timeout"] <= 60
        flags = dict(zip(argv[2::], argv[3::]))
        assert flags["--low-level-retries"] == "2"
        assert flags["--contimeout"] == "15s"


THROTTLED = (
    "googleapi: Error 403: Quota exceeded for quota metric 'Queries' and limit "
    "'Previous quota: Requests per minute' of service 'drive.googleapis.com', rateLimitExceeded"
)


def test_a_throttled_listing_says_google_is_throttling():
    drive = day_reels.RcloneDrive(
        folder_id="FOLDER123",
        token=EMPTY,
        runner=_rclone(rc=1, stderr=f"Failed to lsjson: {THROTTLED}"),
    )
    with pytest.raises(day_reels.DriveReadError, match="Google is throttling Drive reads"):
        drive.list_requests()


def test_a_timeout_while_throttled_says_google_is_throttling():
    def runner(argv, **kwargs):
        raise subprocess.TimeoutExpired(
            argv, kwargs["timeout"], stderr=f"DEBUG : pacer: {THROTTLED}".encode()
        )

    drive = day_reels.RcloneDrive(folder_id="FOLDER123", token=EMPTY, runner=runner)
    with pytest.raises(day_reels.DriveReadError, match="Google is throttling Drive reads"):
        drive.list_requests()


def test_a_plain_timeout_still_says_it_timed_out():
    def runner(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    drive = day_reels.RcloneDrive(folder_id="FOLDER123", token=EMPTY, runner=runner)
    with pytest.raises(day_reels.DriveReadError, match="timed out"):
        drive.list_requests()


# --- tracking record ---------------------------------------------------------


def test_a_queued_reel_gets_a_tracking_record_its_publish_can_update(tmp_path):
    from gomoveshift.tracking import TrackingStore

    drive = FakeDrive({"day10.json": _request()})
    outcomes, calls = _run(tmp_path, drive)
    assert [o.state for o in outcomes] == ["enqueued"]

    store = TrackingStore()
    project = f"day-reel-{VIDEO_ID}"
    record = store.load(project)
    assert [s.index for s in record.shorts] == [0]
    assert record.shorts[0].content.duration_sec == 21.0
    assert Path(record.shorts[0].file) == calls[0][1]

    # The publish hook's one write into tracking now finds the reel.
    store.update_platform_id(project, 0, "youtube", "abc123")
    assert store.load(project).shorts[0].platform_ids == {"youtube": "abc123"}


def test_a_tracking_failure_never_undoes_a_queued_reel(tmp_path):
    def broken(*args):
        raise OSError("disk full")

    drive = FakeDrive({"day10.json": _request()})
    outcomes = day_reels.process_requests(
        drive,
        state_dir=tmp_path / "state",
        storage_path=tmp_path / "queue",
        apply=True,
        now_utc="2026-11-25T23:00:00+00:00",
        privacy_reporter=_verified(),
        renderer=_renderer([]),
        location_check=lambda path: True,
        gpu_lock=day_reels.no_gpu_lock,
        journal_link=lambda recording_date: DAY_10,
        register_tracking=broken,
        trip_country_lookup=lambda journal_url, recording_date: "Ireland",
        photo_post_live=lambda link: PHOTO_LIVE,
        cadence=lambda: CADENCE,
        place_check=lambda source, place: (place or "County Donegal", ""),
    )
    assert [o.state for o in outcomes] == ["enqueued"]
    assert "tracking record not written: disk full" in outcomes[0].reason
    assert len(_rows(tmp_path)) == 3


# --- the site on every reel, the journal day as its first comment -----------


def test_every_day_reel_gets_its_journal_day_as_the_first_comment(tmp_path):
    drive = FakeDrive({"day10.json": _request()})
    _run(tmp_path, drive)
    conn = open_queue_db(tmp_path / "queue")
    try:
        got = dict(conn.execute("SELECT platform, first_comment_text FROM deliveries"))
    finally:
        conn.close()
    # Instagram links are not clickable, so its comment points at the bio link instead.
    said = "Wed 25 Nov 2026 in full: " + DAY_10
    bio = "Wed 25 Nov 2026 in full: link in our bio."
    assert got == {"facebook": said, "instagram": bio, "youtube": said}


def test_the_first_comment_names_the_day_and_a_link_without_one_stays_bare():
    # Owner's wording (2026-12-02), the date in place of the day number (2026-12-08):
    # "<date> in full: <journal day link>".
    day_17 = "https://gomoveshift.com/journeys/ireland-2026-11/#day-17"
    assert day_reels.journal_first_comment(
        ("facebook", "instagram", "youtube"), day_17, "2026-11-30"
    ) == {
        "facebook": "Mon 30 Nov 2026 in full: " + day_17,
        "instagram": "Mon 30 Nov 2026 in full: link in our bio.",
        "youtube": "Mon 30 Nov 2026 in full: " + day_17,
    }
    page = "https://gomoveshift.com/journeys/ireland-2026-11/"
    assert day_reels.journal_first_comment(("facebook",), page) == {"facebook": page}
    # No dated day link to name: Instagram's comment is the bare bio pointer, no hashtags.
    assert day_reels.journal_first_comment(("instagram",), page) == {
        "instagram": "Read the full day: link in our bio."
    }


_AUDIO_PLAN = reel_audio.AudioPlan(
    reel_audio.AudioReport(has_audio=True, integrated_lufs=-20.0),
    "highpass=f=100:p=2,volume=6.00dB",
)


def test_default_renderer_burns_the_site_over_the_privacy_render(tmp_path, monkeypatch):
    from gomoveshift.pipeline.photos import night_private_video

    rendered, cmds = [], []

    def private(source, output, mask):
        rendered.append(Path(output))
        Path(output).write_bytes(b"blurred")
        return {"masked_frames": 4}

    def run(cmd, **kw):
        if cmd[0] == "ffprobe":  # the frame size every box is placed on
            return subprocess.CompletedProcess(
                cmd, 0, '{"streams": [{"width": 1080, "height": 1920}]}', ""
            )
        cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"blurred + site")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    checked = []

    def plan(path):
        checked.append(Path(path))
        return _AUDIO_PLAN

    monkeypatch.setattr(night_private_video, "_render_private_video", private)
    monkeypatch.setattr(reel_audio, "plan_reel_audio", plan)
    monkeypatch.setattr(subprocess, "run", run)
    output = tmp_path / "short_01.mp4"
    evidence = day_reels._default_renderer(
        tmp_path / "in.mp4", output, tmp_path / "m.mkv",
        title="Day 20", place="County Donegal", country="Ireland",
    )  # fmt: skip

    assert output.read_bytes() == b"blurred + site"
    layout = evidence.pop("text_layout")
    assert layout["subject"]["whole_reel"] is None and layout["subject_clear"] is True
    assert evidence == {
        "masked_frames": 4,
        "site_text": "gomoveshift.com",
        "title_card": "Day 20",
        "place": "County Donegal",
        "audio": _AUDIO_PLAN.evidence(),
    }
    (cmd,) = cmds
    assert cmd[cmd.index("-i") + 1] == str(rendered[0]), "the site goes over the blurred video"
    assert checked == [rendered[0]], "the sound is checked on the blurred video"
    assert cmd[cmd.index("-af") + 1] == _AUDIO_PLAN.audio_filter, "and fixed in the same encode"
    assert cmd[cmd.index("-c:a") + 1] == "aac"
    assert "gomoveshift.com" in cmd[cmd.index("-vf") + 1]
    assert cmd[cmd.index("-map_metadata") + 1] == "-1"
    assert not rendered[0].exists(), "the intermediate render is removed"


def test_a_failed_site_burn_raises_and_leaves_no_output(tmp_path, monkeypatch):
    from gomoveshift.pipeline.photos import night_private_video

    monkeypatch.setattr(
        night_private_video,
        "_render_private_video",
        lambda s, o, m: Path(o).write_bytes(b"x") and {},
    )
    monkeypatch.setattr(reel_audio, "plan_reel_audio", lambda path: _AUDIO_PLAN)
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "boom")
    )
    output = tmp_path / "short_01.mp4"
    with pytest.raises(RuntimeError, match="boom"):
        day_reels._default_renderer(tmp_path / "in.mp4", output, tmp_path / "m.mkv")
    assert not output.exists()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
@pytest.mark.parametrize("width, height", [(1080, 1920), (720, 1280)])
def test_site_text_is_small_bottom_right_and_clear_of_the_button_column(
    tmp_path, monkeypatch, width, height
):
    import numpy as np

    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    black = tmp_path / "black.mp4"
    _REAL_RUN(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=black:s={width}x{height}:d=1",
            "-pix_fmt",
            "yuv420p",
            str(black),
        ],
        check=True,
    )
    out = tmp_path / "site.mp4"
    day_reels.burn_site_text(black, out)
    frame = _REAL_RUN(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            "0.5",
            "-i",
            str(out),
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    lit = np.argwhere(np.frombuffer(frame, np.uint8).reshape(height, width) > 128)
    ys, xs = lit[:, 0] / height, lit[:, 1] / width
    assert len(lit), "the site text is drawn"
    # Intentionally changed (owner, 2026-12-05): the zone's bottom is 77.1 % (was 65 %)
    # and the button column's lowest step is at 78.7 % of the width (was 82.2 %).
    zone = reel_safe_zone.zone(width, height)
    assert xs.min() > 0.3 and xs.max() < zone.corner_left / width, (
        "right half, left of the button column"
    )
    assert ys.min() > 0.70 and ys.max() < zone.bottom / height, (
        "bottom edge of the app safe zone, above the caption"
    )
    assert ys.max() - ys.min() < 0.03, "small: one short line"


# --- the opening title card ---------------------------------------------------


def _titled(tmp_path, **over):
    calls = []
    renderer = _renderer(calls)
    _run(tmp_path, FakeDrive({"day10.json": _request(**over)}), renderer=renderer)
    return renderer.titles


def test_every_day_reel_opens_with_its_day_title_card_by_default(tmp_path):
    assert _titled(tmp_path) == ["Wed 25 Nov 2026"]


def test_a_request_can_name_its_title_card_words_but_never_turn_it_off(tmp_path):
    assert _titled(tmp_path / "a", title_card="Day 10 Recap") == ["Day 10 Recap"]
    with pytest.raises(ValueError, match="title_card"):
        day_reels.parse_request("r.json", _request(title_card=False))


@pytest.mark.parametrize("words", ["Day 15 Recap", "Day 1", "Day 100", "Recap"])
def test_title_card_words_that_do_not_name_the_day_are_refused(tmp_path, words):
    outcomes, calls = _run(tmp_path, FakeDrive({"r.json": _request(title_card=words)}))
    assert [o.state for o in outcomes] == ["refused"] and "Wed 25 Nov 2026" in outcomes[0].reason
    assert calls == [] and _rows(tmp_path) == []


def test_a_link_without_a_day_is_refused_never_queued_without_its_card(tmp_path):
    bare = "https://gomoveshift.com/journeys/ireland-2026-11/"
    outcomes, calls = _run(tmp_path, FakeDrive({"r.json": _request()}), journal_link=lambda d: bare)
    assert [o.state for o in outcomes] == ["refused"] and "#day-N" in outcomes[0].reason
    assert calls == [] and _rows(tmp_path) == []
    with pytest.raises(ValueError, match="day-N"):
        day_reels.parse_request("r.json", _request(journal_url=bare))


@pytest.mark.parametrize("bad", ["", "  ", "x" * 41, "two\nlines", 3, True, False])
def test_a_bad_title_card_is_refused(bad):
    with pytest.raises(ValueError, match="title_card"):
        day_reels.parse_request("r.json", _request(title_card=bad))


def _flag_png(tmp_path):
    from PIL import Image

    path = tmp_path / "flag-IE.png"
    Image.new("RGBA", (136, 104), (0, 155, 98, 255)).save(path)
    return path


def test_title_card_filter_draws_the_flag_and_the_title_for_three_seconds(tmp_path):
    vf = day_reels.site_text_filter("Day 15 Recap", flag=_flag_png(tmp_path))
    assert f"movie='{tmp_path / 'flag-IE.png'}'" in vf and "[in][gmsflag]overlay=" in vf
    assert "Day 15 Recap" in vf and vf.count("enable='lt(t,3)'") == 2
    assert vf.endswith(day_reels.site_text_filter()), "the site still runs the whole reel"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_title_card_filter_renders_with_ffmpeg(tmp_path, monkeypatch):
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=gray:s=360x640:d=4",
            "-pix_fmt",
            "yuv420p",
            str(src),
        ],
        check=True,
    )
    day_reels.burn_site_text(src, out, "Day 15 Recap")
    assert out.stat().st_size > 0


# --- the place shown on screen ------------------------------------------------


def _placed(tmp_path, **over):
    seen = []

    def render(source, output, mask, title="", **kw):
        seen.append(kw.get("place", ""))
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 12}

    _run(tmp_path, FakeDrive({"day10.json": _request(**over)}), renderer=render)
    return seen


def test_a_request_can_name_the_place_its_reel_shows(tmp_path):
    assert _placed(tmp_path / "a", place="County Donegal") == ["County Donegal"]
    assert _placed(tmp_path / "b") == ["County Donegal"], "no place named: the clip's county"


@pytest.mark.parametrize("bad", ["", "  ", "x" * 41, "two\nlines", 3, True, False])
def test_a_bad_place_is_refused(bad):
    with pytest.raises(ValueError, match="place"):
        day_reels.parse_request("r.json", _request(place=bad))


def test_place_filter_shows_the_place_for_the_whole_reel_beside_the_site():
    vf = day_reels.site_text_filter("Day 17 Recap", place="County Donegal")
    place = [f for f in vf.split(",drawtext=") if "County Donegal" in f]
    assert len(place) == 1 and "enable=" not in place[0], "shown the whole reel"
    assert vf.endswith(day_reels.site_text_filter()), "the site still runs the whole reel"
    assert vf.startswith(day_reels.title_card_filter("Day 17 Recap"))
    assert "County Donegal" not in day_reels.site_text_filter("Day 17 Recap")


def test_place_line_sits_above_the_site_and_a_long_name_goes_on_two_lines():
    # Intentionally changed (owner, 2026-12-04): the low lines end left of the
    # bottom-right button column (x 850 at 1080 wide since 2026-12-05, was 853), not at
    # the zone's right edge; a long name goes on two lines instead of shrinking past
    # the readable floor.
    vf = day_reels.place_filter("County Donegal")
    assert ":x='835-text_w'" in vf, "right edge: button column 850 - box, outline, shadow"
    site_y = day_reels.site_box()[1]
    place_y = day_reels.place_box("County Donegal")
    assert place_y[1] + place_y[3] < site_y, "stacked above the site's box"
    assert day_reels.place_font_size("County Donegal") == 0.045
    size, lines = day_reels.place_lines("Glenveagh National Park, County Donegal")
    assert lines == ("Glenveagh National Park,", "County Donegal")
    assert size >= reel_safe_zone.TEXT_MIN
    assert day_reels.place_filter("Glenveagh National Park, County Donegal").count("drawtext") == 2
    with pytest.raises(ValueError, match="too long to read"):
        day_reels.place_lines("x" * 40)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_place_filter_renders_with_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=gray:s=360x640:d=4",
            "-pix_fmt",
            "yuv420p",
            str(src),
        ],
        check=True,
    )
    day_reels.burn_site_text(src, out, "Day 17 Recap", place="County Donegal")
    assert out.stat().st_size > 0


# --- the quote shown on screen ------------------------------------------------

QUOTE = "Solitude is an invitation for the soul to come alive."


def _quoted(tmp_path, **over):
    seen = []

    def render(source, output, mask, title="", **kw):
        seen.append(kw.get("quote", ""))
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 12}

    # The quote's place rule reads the gazetteer the place labels use (a tiny fixture).
    gaz = Path(__file__).parent / "fixtures" / "geonames_IE_quote_places.txt"
    _run(tmp_path, FakeDrive({"day10.json": _request(**over)}), renderer=render, gazetteer=gaz)
    return seen


def test_a_request_can_name_a_quote_for_its_reel(tmp_path):
    # Intentionally changed (Irish quote gate, Dec 6 2026): a quote needs its source
    # record, and the reel burns the words then the attribution.
    shown = _quoted(tmp_path / "a", quote=QUOTE, quote_source=quote_source())
    assert shown == [f"{QUOTE} \u2014 Test Songwriter, Placeholder Air"]
    assert _quoted(tmp_path / "b") == [""], "no quote unless the request names one"


@pytest.mark.parametrize(
    ("county", "state"), [("County Donegal", "refused"), ("County Kerry", "enqueued")]
)
def test_a_quote_naming_a_place_outside_the_clips_county_refuses_the_reel(tmp_path, county, state):
    # Owner, Dec 6 2026: "Cliffs of Dooneen" refused for a Donegal reel (Dooneen is in
    # Kerry). The render checks it again against the clip's own county, even for a quote
    # record (entered by hand) that lists no places.
    words = "Down by the Cliffs of Dooneen"
    gaz = Path(__file__).parent / "fixtures" / "geonames_IE_quote_places.txt"
    rendered = []

    def render(source, output, mask, title="", **kw):
        rendered.append(kw.get("quote"))
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 12}

    drive = FakeDrive({"day10.json": _request(quote=words, quote_source=quote_source(places=[]))})
    outcomes, _ = _run(
        tmp_path, drive, renderer=render, gazetteer=gaz, quote_county=lambda source, fixes: county
    )
    assert outcomes[0].state == state, outcomes[0].reason
    if state == "refused":
        assert "quote refused" in outcomes[0].reason
        assert "'Dooneen' is in County Kerry, not the clip's County Donegal" in outcomes[0].reason
        assert rendered == [], "refused before the render"
    else:
        assert rendered == [f"{words} \u2014 Test Songwriter, Placeholder Air"]


def test_a_quote_with_no_gazetteer_to_check_it_refuses_the_reel(tmp_path):
    drive = FakeDrive({"day10.json": _request(quote=QUOTE, quote_source=quote_source())})
    outcomes, _ = _run(tmp_path, drive)
    assert outcomes[0].state == "refused" and "no gazetteer" in outcomes[0].reason


@pytest.mark.parametrize("bad", ["", "  ", "x" * 91, "two\nlines", 3, True, False])
def test_a_bad_quote_is_refused(bad):
    with pytest.raises(ValueError, match="quote"):
        day_reels.parse_request("r.json", _request(quote=bad))


def test_a_long_quote_breaks_into_balanced_lines():
    # Intentionally changed (quote readability): the larger minimum size means a
    # 56-character quote needs three lines to stay inside the width limit.
    assert day_reels.quote_lines(QUOTE) == (
        "Solitude is an",
        "invitation for the",
        "soul to come alive.",
    )
    assert day_reels.quote_lines("Go west.") == ("Go west.",)


def test_quote_filter_fades_in_after_the_title_card_in_the_space_it_leaves():
    vf = day_reels.quote_filter(QUOTE, after=day_reels.TITLE_CARD_SECONDS)
    lines = vf.split(",drawtext=")
    assert len(lines) == len(day_reels.quote_lines(QUOTE)), "one drawtext per line"
    start = day_reels.TITLE_CARD_SECONDS + day_reels.QUOTE_GAP_SECONDS
    end = start + day_reels.QUOTE_SECONDS
    for line in lines:
        assert f"enable='between(t,{start:g},{end:g})'" in line
        assert "alpha='" in line, "fades in and out"
        assert ":x='(w-text_w)/2'" in line, "centred, clear of both side margins"
    # Intentionally changed (footage-driven placement): the top line sits at the
    # placed box top plus its padding, not at the fixed flag spot.
    vf2 = day_reels.quote_filter(QUOTE, width=1080, height=1920, top=400)
    pad = day_reels.quote_style_px(1080, 1920)["pad"]
    assert f":y='{400 + pad}'" in vf2.split(",drawtext=")[0]
    size = day_reels.quote_font_size(QUOTE)
    widest = max(len(line) for line in day_reels.quote_lines(QUOTE))
    assert size >= day_reels._QUOTE_MIN_FONT_SIZE, "never below the readable floor"
    assert widest * size * day_reels._PLACE_EM_WIDTH <= day_reels._QUOTE_MAX_WIDTH
    # Intentionally changed: the readable minimum size needs 0.68 of the width (owner's
    # cap), not the old 0.64; 0.16 each side still clears the like/comment/share column.
    assert day_reels._QUOTE_MAX_WIDTH <= 0.68


def test_with_no_title_card_the_quote_opens_the_reel():
    vf = day_reels.quote_filter(QUOTE, after=0)
    assert f"between(t,{day_reels.QUOTE_GAP_SECONDS:g}," in vf


def test_site_text_filter_adds_the_quote_only_when_asked():
    vf = day_reels.site_text_filter("Day 18 Recap", place="Dooey Beach, Donegal", quote=QUOTE)
    assert "Solitude is an" in vf and "soul to come alive." in vf
    assert vf.endswith(day_reels.site_text_filter()), "the site still runs the whole reel"
    assert "Solitude" not in day_reels.site_text_filter("Day 18 Recap", place="Dooey Beach")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_quote_filter_renders_with_ffmpeg(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    src, out = tmp_path / "in.mp4", tmp_path / "out.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=gray:s=360x640:d=10",
            "-pix_fmt",
            "yuv420p",
            str(src),
        ],
        check=True,
    )
    day_reels.burn_site_text(src, out, "Day 18 Recap", place="Dooey Beach", quote=QUOTE)
    assert out.stat().st_size > 0


# --- the quote must be readable on any background ----------------------------


def test_quote_is_drawn_no_smaller_than_the_floor_and_larger_than_before():
    assert day_reels.quote_font_size(QUOTE) == day_reels._QUOTE_MIN_FONT_SIZE >= 0.05
    assert day_reels.quote_font_size("Go west.") >= 0.05
    assert day_reels.quote_font_size(QUOTE) > 0.041, "clearly larger than the old shrunk size"
    vf = day_reels.quote_filter(QUOTE, width=1080, height=1920)
    assert "fontsize='min(w,h)*0.05'" in vf


def test_quote_wraps_to_as_many_lines_as_needed_within_the_width_limit():
    lines = day_reels.quote_lines(QUOTE)
    assert " ".join(lines) == QUOTE
    assert len(lines) == 3
    size = day_reels.quote_font_size(QUOTE)
    for line in lines:
        assert len(line) * size * day_reels._PLACE_EM_WIDTH <= day_reels._QUOTE_MAX_WIDTH
    assert day_reels._QUOTE_MAX_WIDTH <= 0.68
    assert day_reels.quote_lines("Go west.") == ("Go west.",)


def test_a_quote_that_cannot_fit_at_the_minimum_size_is_refused_not_shrunk():
    with pytest.raises(ValueError, match="quote"):
        day_reels.quote_lines("Supercalifragilisticexpialidocious")
    with pytest.raises(ValueError, match="quote"):
        day_reels.parse_request("r.json", _request(quote="x" * 40))
    day_reels.parse_request("r.json", _request(quote=QUOTE, quote_source=quote_source()))


def test_outline_shadow_and_box_scale_with_the_frame():
    small = day_reels.quote_style_px(1080, 1920)
    big = day_reels.quote_style_px(2160, 3840)
    assert big["border"] >= 2 * small["border"] - 1
    assert big["shadow"] >= 2 * small["shadow"] - 1
    assert big["pad"] == 2 * small["pad"]
    assert big["border"] > 3, "no longer a fixed 3 px on a 4K-tall frame"
    vf = day_reels.quote_filter(QUOTE, width=2160, height=3840, opacity=0.6)
    assert f"borderw={big['border']}" in vf
    assert f"shadowx={big['shadow']}:shadowy={big['shadow']}" in vf
    assert f"boxborderw={big['pad']}" in vf


def test_quote_filter_has_a_translucent_box_that_fades_with_the_text():
    vf = day_reels.quote_filter(QUOTE, width=1080, height=1920, opacity=0.62)
    for part in vf.split(",drawtext="):
        assert "box=1:boxcolor=black@0.62" in part
        assert "alpha='" in part


def test_scrim_opacity_dark_mid_and_white_backgrounds():
    assert day_reels.scrim_opacity(0.0) == day_reels._QUOTE_SCRIM_FLOOR
    assert day_reels.scrim_opacity(0.05) == day_reels._QUOTE_SCRIM_FLOOR
    mid = day_reels.scrim_opacity(0.5)
    white = day_reels.scrim_opacity(1.0)
    assert day_reels._QUOTE_SCRIM_FLOOR <= mid <= white <= day_reels._QUOTE_SCRIM_CAP
    assert white > mid
    for luma, opacity in ((0.0, day_reels._QUOTE_SCRIM_FLOOR), (0.5, mid), (1.0, white)):
        assert day_reels.text_contrast(luma, opacity) >= 4.5


def test_scrim_opacity_is_the_smallest_that_reaches_the_contrast():
    for luma in (0.55, 0.8, 1.0):
        opacity = day_reels.scrim_opacity(luma)
        if opacity > day_reels._QUOTE_SCRIM_FLOOR:
            assert day_reels.text_contrast(luma, opacity - 0.01) < 4.5


def test_scrim_opacity_fails_when_the_cap_cannot_reach_the_contrast():
    with pytest.raises(ValueError, match="contrast"):
        day_reels.scrim_opacity(1.0, cap=0.5)
    assert day_reels.scrim_opacity(1.0, cap=0.85) <= 0.85


def _solid(path, colour, size="360x640"):
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
            "-i", f"color=c={colour}:s={size}:d=10", "-pix_fmt", "yuv420p", str(path),
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_frame_size_follows_a_phone_clips_rotation_tag(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    flat, tagged = tmp_path / "flat.mp4", tmp_path / "tagged.mp4"
    _solid(flat, "gray", size="640x360")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-display_rotation", "90", "-i", str(flat)]
        + ["-c", "copy", str(tagged)],
        check=True,
        capture_output=True,
    )
    assert day_reels._frame_size(flat) == (640, 360)
    assert day_reels._frame_size(tagged) == (360, 640), "displayed upright, as filters see it"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_background_luma_is_measured_from_the_video_in_the_quote_region(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    white, black = tmp_path / "w.mp4", tmp_path / "b.mp4"
    _solid(white, "white")
    _solid(black, "black")
    assert day_reels.measure_quote_luma(white, 360, 640, 3, 8, 3) > 0.9
    assert day_reels.measure_quote_luma(black, 360, 640, 3, 8, 3) < 0.05


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_burning_a_quote_over_white_picks_a_stronger_scrim_than_over_black(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    seen = []
    real = day_reels.site_text_filter

    def spy(*a, **kw):
        seen.append(kw.get("quote_opacity"))
        return real(*a, **kw)

    monkeypatch.setattr(day_reels, "site_text_filter", spy)
    for name in ("white", "black"):
        src = tmp_path / f"{name}.mp4"
        _solid(src, name)
        day_reels.burn_site_text(src, tmp_path / f"{name}-out.mp4", "Day 1", quote=QUOTE)
    assert seen[0] > seen[1] == day_reels._QUOTE_SCRIM_FLOOR


# --- the quote goes where the footage has the least detail ---------------------

FRAME = (1080, 1920)
BLOCK = 300


def _scores(**by_top):
    return {int(k[1:]): v for k, v in by_top.items()}


def test_the_quietest_band_wins():
    scores = {300: 40, 500: 5, 700: 30, 900: 12}
    assert day_reels.choose_quote_top(scores, BLOCK, FRAME) == 500


def test_a_tie_goes_to_the_higher_band_sky_first():
    scores = {900: 6, 300: 6, 600: 6, 700: 3.6, 740: 4.4}
    assert day_reels.choose_quote_top(scores, BLOCK, FRAME) == 700
    assert day_reels.choose_quote_top({900: 6, 300: 6, 600: 6}, BLOCK, FRAME) == 300


def test_bands_outside_the_platform_safe_zone_are_never_chosen():
    low, high = day_reels._quote_safe_zone(*FRAME)
    # Intentionally changed (owner, 2026-12-05): the zone is 13 % to 77.1 % (was 15-65 %).
    area = reel_safe_zone.zone(*FRAME)
    assert low >= area.top and high <= area.bottom
    scores = {0: 0, low - 1: 0, high - BLOCK + 1: 0, 1700: 0, low + 400: 9}
    assert day_reels.choose_quote_top(scores, BLOCK, FRAME) == low + 400
    with pytest.raises(ValueError, match="cover the scene"):
        day_reels.choose_quote_top({0: 0, 1700: 0}, BLOCK, FRAME)


def test_no_band_under_the_detail_limit_refuses_the_quote():
    limit = day_reels._QUOTE_MAX_DETAIL
    busy = {t: limit + 5 for t in range(300, 1200, 50)}
    with pytest.raises(ValueError, match="cover the scene"):
        day_reels.choose_quote_top(busy, BLOCK, FRAME)
    assert day_reels.choose_quote_top({**busy, 650: limit}, BLOCK, FRAME) == 650


def test_candidate_tops_stay_in_the_safe_zone():
    low, high = day_reels._quote_safe_zone(*FRAME)
    block = day_reels.quote_region(*FRAME, 3, 0)[1]
    tops = day_reels.quote_candidate_tops(*FRAME, 3)
    assert tops[0] == low and tops[-1] + block <= high and len(tops) > 40


def _scene(path, vf, size="360x640"):
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=gray:s={size}:d=10"]
        + ["-vf", vf, "-pix_fmt", "yuv420p", str(path)],
        check=True,
        capture_output=True,
    )


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_detail_sees_a_thin_horizon_and_plain_areas_stay_quiet(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    src = tmp_path / "horizon.mp4"
    _scene(src, "drawbox=x=0:y=320:w=iw:h=2:color=white:t=fill")  # 1 line across the middle
    scores = day_reels.measure_quote_detail(src, 360, 640, 1, 8, 3)
    h = 640
    block = day_reels.quote_region(360, h, 1, 0)[1]
    on_line = [v for t, v in scores.items() if t <= 320 < t + block]
    off_line = [v for t, v in scores.items() if t + block < 300 or t > 340]
    assert on_line and off_line
    assert min(on_line) > day_reels._QUOTE_MAX_DETAIL, "a thin horizon counts as busy"
    assert max(off_line) < 1, "plain gray is quiet"
    assert day_reels.choose_quote_top(scores, block, (360, h)) in range(0, 640) and not (
        day_reels.choose_quote_top(scores, block, (360, h))
        <= 320
        < day_reels.choose_quote_top(scores, block, (360, h)) + block
    )


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_burn_places_the_quote_off_the_busy_band_and_measures_there(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    src = tmp_path / "ridge.mp4"
    # Plain sky over a striped lower half: the quote belongs in the sky.
    stripes = ",".join(
        f"drawbox=x=0:y={y}:w=iw:h=4:color=white:t=fill" for y in range(300, 640, 12)
    )
    _scene(src, stripes)
    seen = {}
    real = day_reels.site_text_filter

    def spy(*a, **kw):
        seen.update(kw)
        return real(*a, **kw)

    monkeypatch.setattr(day_reels, "site_text_filter", spy)
    luma_at = []
    real_luma = day_reels.measure_quote_luma

    def luma_spy(*a, **kw):
        luma_at.append(a[6] if len(a) > 6 else kw.get("top"))
        return real_luma(*a, **kw)

    monkeypatch.setattr(day_reels, "measure_quote_luma", luma_spy)
    day_reels.burn_site_text(src, tmp_path / "o.mp4", "Day 1", quote="Go west.")
    top = seen["layout"].quote_top
    assert top is not None and luma_at == [top], "contrast is read at the placed box"
    assert top + day_reels.quote_region(360, 640, 1, 0)[1] <= 300 + 4


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_burn_refuses_when_every_band_is_busy(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", _REAL_RUN)
    src = tmp_path / "busy.mp4"
    stripes = ",".join(f"drawbox=x=0:y={y}:w=iw:h=4:color=white:t=fill" for y in range(0, 640, 12))
    _scene(src, stripes)
    out = tmp_path / "o.mp4"
    with pytest.raises(RuntimeError, match="cover the scene"):
        day_reels.burn_site_text(src, out, "Day 1", quote="Go west.")
    assert not out.exists()


def test_drop_local_request_carries_the_quote(tmp_path):
    reel = tmp_path / "reel.mp4"
    reel.write_bytes(b"reel")
    request = day_reels.drop_local_request(
        tmp_path / "inbox",
        reel,
        reel_id="day18-reel",
        caption=CAPTION,
        recording_date="2026-12-03",
        journal_url="https://gomoveshift.com/journeys/ireland-2026-11/#day-18",
        quote=QUOTE,
        quote_source=quote_source(),  # Intentionally changed: a quote carries its source
    )
    doc = json.loads(request.read_text())
    assert doc["quote"] == QUOTE and doc["quote_source"] == quote_source()


def test_drop_local_request_refuses_a_quote_without_its_source(tmp_path):
    reel = tmp_path / "reel.mp4"
    reel.write_bytes(b"reel")
    with pytest.raises(ValueError, match="no source record"):
        day_reels.drop_local_request(
            tmp_path / "inbox", reel, reel_id="day18-reel", caption=CAPTION,
            recording_date="2026-12-03",
            journal_url="https://gomoveshift.com/journeys/ireland-2026-11/#day-18", quote=QUOTE,
        )  # fmt: skip
    assert not (tmp_path / "inbox" / "day18-reel.json").exists()


# --- reels left on this machine -----------------------------------------------


def _reel_file(tmp_path, name="reel.mp4"):
    path = tmp_path / name
    path.write_bytes(b"local reel bytes")
    return path


def test_a_local_reel_is_queued_to_all_three_with_the_day_link(tmp_path, _fake_ffprobe):
    inbox = tmp_path / "inbox"
    request = day_reels.drop_local_request(
        inbox,
        _reel_file(tmp_path),
        reel_id="ireland-2026-11-day10",
        caption=CAPTION,
        recording_date="2026-11-25",
        journal_url=DAY_10,
    )
    assert request.name == "ireland-2026-11-day10.json"
    copied, calls = [], []
    plain = _renderer(calls)

    def render(source, output, mask, title="", **_shown):
        copied.append(Path(source).read_bytes())
        return plain(source, output, mask, title=title)

    outcomes, _ = _run(tmp_path, day_reels.LocalInbox(inbox), renderer=render)
    assert [o.state for o in outcomes] == ["enqueued"]
    assert outcomes[0].name == "local:ireland-2026-11-day10.json"
    assert copied == [b"local reel bytes"]
    assert [r[0] for r in _rows(tmp_path)] == ["facebook", "instagram", "youtube"]
    said = "Wed 25 Nov 2026 in full: " + DAY_10
    assert _record(tmp_path)["first_comment_by_platform"] == {
        "facebook": said,
        "instagram": "Wed 25 Nov 2026 in full: link in our bio.",
        "youtube": said,
    }
    again, _ = _run(tmp_path, day_reels.LocalInbox(inbox))
    assert [o.state for o in again] == ["done"]


def test_a_local_request_is_written_after_its_reel_and_never_twice(tmp_path):
    inbox = tmp_path / "inbox"
    kwargs = dict(
        reel_id="ireland-2026-11-day10",
        caption=CAPTION,
        recording_date="2026-11-25",
        journal_url=DAY_10,
        title_card="Day 10 Recap",
    )
    day_reels.drop_local_request(inbox, _reel_file(tmp_path), **kwargs)
    doc = json.loads((inbox / "ireland-2026-11-day10.json").read_text())
    assert "platforms" not in doc, "a request that names none goes to all three"
    assert doc["title_card"] == "Day 10 Recap"
    assert (inbox / "ireland-2026-11-day10.mp4").read_bytes() == b"local reel bytes"
    with pytest.raises(ValueError, match="already"):
        day_reels.drop_local_request(inbox, _reel_file(tmp_path), **kwargs)


@pytest.mark.parametrize(
    "over, needle",
    [
        ({"journal_url": "https://example.com/x"}, "journal_url"),
        ({"reel_id": "a/b"}, "video_file_id"),
        ({"caption": ""}, "caption"),
    ],
)
def test_a_bad_local_request_is_refused_before_anything_is_written(tmp_path, over, needle):
    kwargs = dict(
        reel_id="ireland-2026-11-day10",
        caption=CAPTION,
        recording_date="2026-11-25",
        journal_url=DAY_10,
    )
    kwargs.update(over)
    with pytest.raises(ValueError, match=needle):
        day_reels.drop_local_request(tmp_path / "inbox", _reel_file(tmp_path), **kwargs)
    assert not (tmp_path / "inbox").exists()


def test_a_local_request_without_its_reel_is_held_not_refused(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "lonely-day-reel.json").write_text(_request(video_file_id="lonely-day-reel"))
    outcomes, _ = _run(tmp_path, day_reels.LocalInbox(inbox))
    assert [o.state for o in outcomes] == ["held"]
    assert "not in" in outcomes[0].reason


# --- sound -------------------------------------------------------------------


def _sound_renderer(audio):
    def render(source, output, mask, title="", **_shown):
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 12, "audio": audio}

    return render


def test_sound_the_render_could_not_fix_is_named_on_the_outcome(tmp_path):
    audio = {"checked": True, "problems": ["wind_rumble", "sound_cuts_out"]}
    audio["unfixed"] = ["sound_cuts_out"]
    drive = FakeDrive({"day10.json": _request()})
    outcomes, _ = _run(tmp_path, drive, renderer=_sound_renderer(audio))

    assert [o.state for o in outcomes] == ["enqueued"], "sound never holds a reel"
    assert "sound has stretches with no sound at all" in outcomes[0].reason
    receipt = next((tmp_path / "state").rglob("day_reel_receipt.json"))
    assert json.loads(receipt.read_text())["evidence"]["audio"] == audio


def test_clean_or_fixed_sound_adds_nothing_to_the_outcome(tmp_path):
    audio = {"checked": True, "problems": ["wind_rumble"], "unfixed": []}
    drive = FakeDrive({"day10.json": _request()})
    outcomes, _ = _run(tmp_path, drive, renderer=_sound_renderer(audio))

    assert "sound" not in outcomes[0].reason


def test_an_unchecked_sound_says_so_on_the_outcome():
    note = day_reels.audio_note({"audio": {"checked": False, "error": "ffprobe failed"}})
    assert note == "sound not checked: ffprobe failed"
    assert day_reels.audio_note({}) == ""
    assert day_reels.audio_note({"audio": {"checked": True, "unfixed": ["made_up"]}}) == ""


# --- the title card's flag follows the country ----------------------------------


def test_title_card_flag_follows_the_country_and_is_absent_without_one():
    assert day_reels.flag_code("Ireland") == "IE"
    assert day_reels.flag_code("United States") == "US", "every country, not only Ireland"
    assert day_reels.flag_code("ie") == "IE", "an ISO code is its own flag"
    for none in (None, "", "Atlantis"):
        assert day_reels.flag_code(none) is None, "no (known) country: no flag, never Ireland's"
    plain = day_reels.title_card_filter("Day 3 Recap")
    assert "movie=" not in plain and "overlay=" not in plain
    assert "Day 3 Recap" in plain and plain.count("drawtext=") == 1


def test_parse_request_reads_an_optional_country():
    assert day_reels.parse_request("r.json", _request()).country is None
    request = day_reels.parse_request("r.json", _request(country="United States"))
    assert request.country == "United States"


@pytest.mark.parametrize("bad", ["", "  ", "x" * 61, "two\nlines", 3, True])
def test_a_bad_country_is_refused(bad):
    with pytest.raises(ValueError, match="country"):
        day_reels.parse_request("r.json", _request(country=bad))


def test_a_local_request_carries_its_country_only_when_set(tmp_path):
    kwargs = dict(caption=CAPTION, recording_date="2026-11-25", journal_url=DAY_10)
    day_reels.drop_local_request(
        tmp_path / "a",
        _reel_file(tmp_path),
        reel_id="usa-2026-11-day03",
        country="United States",
        **kwargs,
    )
    assert (
        json.loads((tmp_path / "a" / "usa-2026-11-day03.json").read_text())["country"]
        == "United States"
    )
    day_reels.drop_local_request(
        tmp_path / "b", _reel_file(tmp_path), reel_id="old-2026-11-day03", **kwargs
    )
    assert "country" not in json.loads((tmp_path / "b" / "old-2026-11-day03.json").read_text())


def _countries(tmp_path, **over):
    seen = []

    def render(source, output, mask, title="", **kw):
        seen.append(kw)
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 12}

    _run(tmp_path, FakeDrive({"day10.json": _request(**over)}), renderer=render)
    return seen


def test_the_renderer_gets_the_country_only_when_the_request_names_one(tmp_path):
    asked = _countries(tmp_path / "a", country="United States")
    assert [k["country"] for k in asked] == ["United States"]
    trip = _countries(tmp_path / "b")
    assert [k["country"] for k in trip] == ["Ireland"], "else the trip's country, never none"


# --- a request with no country takes its trip's country from the trip list ------

COUNTRY_TRIPS = json.dumps(
    {
        "trips": [
            {
                "slug": "ireland-2026-11",
                "start": "2026-11-16",
                "days": 14,
                "timezone": "Europe/Dublin",
                "country": "Ireland",
            },
            {
                "slug": "usa-2027-06",
                "start": "2027-06-01",
                "days": 10,
                "timezone": "America/New_York",
                "country": "United States",
            },
        ]
    }
)
US_DAY_3 = "https://gomoveshift.com/journeys/usa-2027-06/#day-3"


def _flag_count(tmp_path, monkeypatch, trips, link, recording_date):
    if trips is None:
        monkeypatch.setattr(day_reels, "_fetch_trips", lambda timeout_s=20.0: (None, "HTTP 503"))
    else:
        monkeypatch.setattr(day_reels, "_fetch_trips", lambda timeout_s=20.0: (trips, ""))
    seen = []

    def render(source, output, mask, title="", **kw):
        seen.append(day_reels.flag_code(kw.get("country")))
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 12}

    drive = FakeDrive({"r.json": _request(recording_date=recording_date)})
    outcomes, _ = _run(
        tmp_path,
        drive,
        renderer=render,
        journal_link=lambda d: link,
        now_utc=f"{recording_date}T23:00:00+00:00",
        trip_country=day_reels.lookup_trip_country,
    )
    assert outcomes[0].state != "refused", outcomes[0].reason
    return seen[0]


def test_an_ireland_trip_without_a_country_in_the_request_gets_the_flag(tmp_path, monkeypatch):
    assert _flag_count(tmp_path, monkeypatch, COUNTRY_TRIPS, DAY_10, "2026-11-25") == "IE"


def test_a_us_trip_without_a_country_in_the_request_gets_its_own_flag(tmp_path, monkeypatch):
    assert _flag_count(tmp_path, monkeypatch, COUNTRY_TRIPS, US_DAY_3, "2027-06-03") == "US"


def test_a_failed_trip_list_lookup_refuses_the_reel_before_any_render(tmp_path, monkeypatch):
    # Intentionally changed (owner, 2026-12-05): a reel with no flag is never rendered.
    monkeypatch.setattr(day_reels, "_fetch_trips", lambda timeout_s=20.0: (None, "HTTP 503"))
    seen = []

    def render(source, output, mask, title="", **kw):
        seen.append(kw)
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 12}

    outcomes, _ = _run(
        tmp_path,
        FakeDrive({"r.json": _request(recording_date="2027-06-03")}),
        renderer=render,
        journal_link=lambda d: US_DAY_3,
        now_utc="2027-06-03T23:00:00+00:00",
        trip_country=day_reels.lookup_trip_country,
    )
    assert outcomes[0].state == "refused" and "flag" in outcomes[0].reason
    assert seen == []


def test_a_lookup_that_raises_refuses_the_reel_it_does_not_crash(tmp_path):
    def broken(journal_url, recording_date):
        raise RuntimeError("boom")

    seen = []

    def render(source, output, mask, title="", **kw):
        seen.append(kw)
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 12}

    outcomes, _ = _run(
        tmp_path, FakeDrive({"r.json": _request()}), renderer=render, trip_country=broken
    )
    # Intentionally changed (owner, 2026-12-05): no country, no flag, no render.
    assert outcomes[0].state == "refused" and "flag" in outcomes[0].reason and seen == []


def test_a_request_country_wins_over_the_trip_list(tmp_path):
    seen = []

    def render(source, output, mask, title="", **kw):
        seen.append(kw.get("country"))
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 12}

    asked = []
    _run(
        tmp_path,
        FakeDrive({"r.json": _request(country="Canada")}),
        renderer=render,
        trip_country=lambda *a: asked.append(a) or "Ireland",
    )
    assert seen == ["Canada"] and asked == []


@pytest.mark.parametrize(
    "link, recording_date, expected",
    [
        (DAY_10, "2026-11-25", "Ireland"),
        (US_DAY_3, "2026-11-25", "United States"),  # the link's trip wins
        ("", "2027-06-10", "United States"),  # last day of the window
        ("", "2027-06-11", None),  # one past it
        ("", "2026-11-15", None),  # the day before the start
        ("https://example.com/journeys/usa-2027-06/", "2027-06-03", "United States"),
    ],
)
def test_trip_country_matches_the_link_then_the_window(link, recording_date, expected):
    assert day_reels.trip_country(COUNTRY_TRIPS, link, recording_date) == expected


def test_trip_country_reads_an_iso_code_and_refuses_junk():
    trips = json.dumps(
        {"trips": [{"slug": "a", "start": "2026-01-01", "days": 5, "country": "IE"}]}
    )
    assert day_reels.trip_country(trips, "", "2026-01-02") == "Ireland"
    junk = json.dumps({"trips": [{"slug": "a", "start": "2026-01-01", "days": 5, "country": 3}]})
    assert day_reels.trip_country(junk, "", "2026-01-02") is None
    assert day_reels.trip_country("not json", "", "2026-01-02") is None


def test_a_place_swapped_for_the_county_is_on_the_outcome_and_the_receipt(tmp_path):
    note = (
        "place 'X' cannot fit the safe zone on two lines; the clip's county 'County Donegal' shown"
    )
    drive = FakeDrive({"day10.json": _request(place="Dungloe")})

    def render(source, output, mask, **shown):
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 12, **shown}

    outcomes, _ = _run(
        tmp_path,
        drive,
        renderer=render,
        place_check=lambda source, place: ("County Donegal", note),
    )
    assert [o.state for o in outcomes] == ["enqueued"] and note in outcomes[0].reason
    receipt = json.loads(next((tmp_path / "state").rglob("day_reel_receipt.json")).read_text())
    assert receipt["place_shown"] == "County Donegal" and receipt["place_note"] == note
    assert receipt["place_requested"] == "Dungloe"


# --- a request name more than one Drive file answers to -------------------------


class ListDrive(FakeDrive):
    """A request folder that, like Drive, can list one name twice (or a case variant,
    or a ``"name (1)"`` copy); every copy reads as ``text``."""

    def __init__(self, names, text):
        super().__init__({})
        self.names, self.text, self.read = list(names), text, []

    def list_requests(self):
        return sorted(self.names)

    def read_request(self, name):
        self.read.append(name)
        return self.text


def _ambiguous_incidents():
    from gomoveshift.health.store import default_data_root, default_incidents_dir, load_all

    rows, _bad = load_all(default_incidents_dir(default_data_root()))
    return [r for r in rows if r["kind"] == day_reels.AMBIGUOUS_NAME_KIND]


@pytest.mark.parametrize(
    "names",
    [["day10.json", "day10.json"], ["day10.json", "DAY10.json"], ["day10.json", "day10 (1).json"]],
)
def test_a_request_name_two_files_answer_to_is_never_read(tmp_path, names):
    drive = ListDrive(names, _request())
    outcomes, calls = _run(tmp_path, drive)
    assert [o.state for o in outcomes] == ["held"]
    assert "more than one file answers to the same name" in outcomes[0].reason
    assert drive.read == [] and drive.downloads == [] and calls == [], "no copy is picked"
    assert _rows(tmp_path) == []
    assert not (tmp_path / "state" / "requests").exists(), "no ledger: retried once fixed"
    incidents = _ambiguous_incidents()
    assert len(incidents) == 1 and incidents[0]["names"] == sorted(names)


def test_the_clash_holds_only_its_own_requests(tmp_path):
    drive = ListDrive(["day10.json", "day10.json", "day11.json"], _request())
    outcomes, _calls = _run(tmp_path, drive, apply=False)
    assert sorted(o.state for o in outcomes) == ["held", "would-process"]
    assert drive.read == ["day11.json"]
    assert _ambiguous_incidents() == [], "a dry run records nothing"


def test_the_clash_incident_is_raised_once_and_closed_when_the_copy_is_gone(tmp_path):
    drive = ListDrive(["day10.json", "day10.json"], _request())
    _run(tmp_path, drive)
    _run(tmp_path, drive)
    assert len(_ambiguous_incidents()) == 1
    drive.names = ["day10.json"]
    outcomes, calls = _run(tmp_path, drive)
    assert drive.read == ["day10.json"] and [o.state for o in outcomes] == ["enqueued"]
    assert len(calls) == 1
    assert all(r["resolved_at"] for r in _ambiguous_incidents())


# --- a reel previewed by journal-day is the reel that renders -----------------


def _previewed_request(inputs_sha):
    return _request(
        journal_url=DAY_10, place="County Donegal", country="Ireland",
        preview_inputs_sha256=inputs_sha,
    )  # fmt: skip


def _inputs_sha(source_bytes):
    request = day_reels.parse_request(
        "r.json", _request(journal_url=DAY_10, place="County Donegal")
    )
    inputs = day_reels.reel_render_inputs(
        request, DAY_10, hashlib.sha256(source_bytes).hexdigest(), "Ireland"
    )
    return day_reels.reel_render_inputs_sha256(inputs)


def test_a_reel_whose_inputs_match_its_preview_renders(tmp_path):
    sha = _inputs_sha(b"phone reel with gps tags")
    drive = FakeDrive({"day10.json": _previewed_request(sha)})
    outcomes, calls = _run(tmp_path, drive)
    assert [o.state for o in outcomes] == ["enqueued"] and calls


def test_a_reel_that_differs_from_its_preview_is_refused_before_any_render(tmp_path):
    sha = _inputs_sha(b"a different mix than the one previewed")
    drive = FakeDrive({"day10.json": _previewed_request(sha)})
    outcomes, calls = _run(tmp_path, drive)
    assert [o.state for o in outcomes] == ["refused"]
    assert "differs from the one the owner previewed" in outcomes[0].reason
    assert not calls
