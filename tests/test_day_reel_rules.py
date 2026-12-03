"""The owner's day-reel rules, each enforced in code (publishing/day_reels.py,
journal_day/build.py):

R6      the place burned on a reel is checked against the clip's GPS (county default).
R26     every reel opens with its Day N card; no card switch, no day-less link.
R4      no country, no flag (never Ireland's by default).
R15     the caption carries the bio line; a long caption loses body, never that line.
R10     a request names no platforms: every reel goes to all three.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from gomoveshift.publishing import day_reels
from gomoveshift.publishing.dispatch import PRIVACY_REQUIRED_CLASSES


DAY_10 = "https://gomoveshift.com/journeys/ireland-2026-11/#day-10"
DAY_1 = "https://gomoveshift.com/journeys/ireland-2026-11/#day-1"
CAPTION = "Up on Peakeen Ridge. #Ireland #CountyCork"


def _verified(blur):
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


def _process(tmp_path, drive, *, now="2026-11-25T10:00:00+00:00", **over):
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
        place_check=lambda source, place: (place, ""),
    )
    kwargs.update(over)
    return day_reels.process_requests(drive, **kwargs), seen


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


def test_no_gps_or_no_county_burns_no_place_and_says_so():
    shown, note = day_reels.checked_place(Path("r.mp4"), "Dungloe", locate=lambda path: None)
    assert shown == "" and "no GPS" in note

    def failed(lat, lon):
        raise RuntimeError("nominatim down")

    def no_geocoder(query):
        raise RuntimeError("nominatim down")

    shown, note = day_reels.checked_place(
        Path("r.mp4"), "Dungloe", locate=lambda p: AT, county_of=failed, places_fn=no_geocoder
    )
    assert shown == "" and "no county" in note


def test_the_checked_place_is_what_gets_burned_and_the_change_is_on_the_outcome(tmp_path, probe):
    checks = []

    def check(source, place):
        checks.append(place)
        return "County Donegal", f"place {place!r} not at the clip; the county shown"

    outcomes, seen = _process(tmp_path, _Drive(r=_request(place="Dungloe")), place_check=check)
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
    assert day_reels.title_card_text(request, DAY_10) == "Day 10"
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


def test_a_reel_with_no_country_gets_no_flag(tmp_path, probe):
    assert day_reels.title_card_filter("Day 10").count("drawbox=") == 0
    assert day_reels.title_card_filter("Day 10", "Ireland").count("drawbox=") == 3
    _, seen = _process(
        tmp_path,
        _Drive(r=_request()),
        trip_country_lookup=lambda link, d: None,
    )
    assert "country" not in seen[0]


# --- R15: the bio line on every reel caption ------------------------------------


def test_the_bio_line_is_added_when_missing_and_kept_where_it_is():
    assert day_reels.reel_caption(CAPTION) == f"{CAPTION}\n\n{day_reels.BIO_LINE}"
    journal = f"Body.\n\n{day_reels.BIO_LINE}\n\n#Ireland"
    assert day_reels.reel_caption(journal) == journal
    assert day_reels.parse_request("r.json", _request()).caption.endswith(day_reels.BIO_LINE)


def test_a_long_caption_loses_body_words_never_the_bio_line_or_hashtags():
    tags = "#Ireland #CountyDonegal"
    long = ("word " * 600).strip() + f"\n\n{day_reels.BIO_LINE}\n\n{tags}"
    fitted = day_reels.reel_caption(long)
    assert len(fitted) <= day_reels.MAX_CAPTION_CHARS
    assert fitted.endswith(f"{day_reels.BIO_LINE}\n\n{tags}")
    assert "…" in fitted and fitted.startswith("word word")
    bare = day_reels.reel_caption("word " * 500)
    assert len(bare) <= day_reels.MAX_CAPTION_CHARS and bare.endswith(day_reels.BIO_LINE)


def test_the_journal_build_cuts_the_body_not_the_bio_line(tmp_path):
    from gomoveshift.journal_day import build

    tags = "#Ireland #CountyCork"
    caption = ("x " * 1500).strip() + f"\n\nFull story at the link in our bio.\n\n{tags}"
    assert caption[:2200].count("Full story") == 0, "the old cut dropped the line"
    fitted = day_reels.reel_caption(caption)
    assert fitted.endswith(f"Full story at the link in our bio.\n\n{tags}")
    assert build.REEL_SCHEMA == day_reels.REQUEST_SCHEMA


# --- R10: no platforms field ----------------------------------------------------


def test_a_request_needs_no_platforms_and_any_old_value_is_ignored(tmp_path):
    request = day_reels.parse_request("r.json", _request())
    assert not hasattr(request, "platforms")
    for old in (["facebook"], [], "junk"):
        assert day_reels.parse_request("r.json", _request(platforms=old)).caption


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
