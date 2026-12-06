"""A county on a person's word for a bracket's gap, and putting cancelled Shorts back.

2026-12-01, the Sep 19 2025 Clonakilty drive: no clip GPS; the trip's Sep 17 track ends by
Clonakilty and its Sep 19 track starts by Kinsale, both County Cork, 43.8 h apart (past the
36 h county cap). Joe vouched that the morning started around Clonakilty and asked for
"County Cork" on the seven Shorts, which had just been cancelled. All data is synthetic."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from gomoveshift.pipeline import bracket_route as br
from gomoveshift.pipeline import longform_metadata as lm
from gomoveshift.publishing.place_label_gate import place_label_problem
from gomoveshift.publishing.plan_bracket_sync import sync_bracket_short_text
from gomoveshift.publishing.plan_io import load_publish_plan
from gomoveshift.publishing.plan_place_attest import AttestRefusedError, attest_bracket_place
from gomoveshift.publishing.queue import (
    RecoveryRefusedError,
    cancel_delivery,
    enqueue,
    open_queue_db,
)
from gomoveshift.publishing.queue_restore import restore_cancelled
from gomoveshift.publishing.youtube_adapter import short_review_refusal

CORK = {"county": "County Cork", "state": None, "country": "Ireland"}
KERRY = {"county": "County Kerry", "state": None, "country": "Ireland"}
BEFORE_END = datetime(2025, 9, 17, 16, 59, 45, tzinfo=timezone.utc)
AFTER_START = datetime(2025, 9, 19, 12, 48, 55, tzinfo=timezone.utc)  # 43.8 h later
WORD = {
    "by": "Joe, 2026-12-01",
    "statement": "started around Clonakilty",
    "at": "2026-12-01T20:11:31Z",
}
PROJECT = "ireland-2025-09-19-clonakilty"
NOW = datetime(2026, 12, 1, 21, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _no_published_titles(monkeypatch):
    monkeypatch.setattr(lm, "load_published_titles", lambda: set())


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _gpx(path: Path, points) -> Path:
    body = "".join(
        f'<trkpt lat="{lat}" lon="{lon}"><time>{_iso(t)}</time></trkpt>' for lat, lon, t in points
    )
    path.write_text(
        '<?xml version="1.0"?><gpx version="1.1" creator="test"><trk><trkseg>'
        f"{body}</trkseg></trk></gpx>"
    )
    return path


def _pair(tmp_path, gap_end=AFTER_START):
    before = _gpx(
        tmp_path / "day13.gpx",
        [(51.62, -8.88, BEFORE_END - timedelta(minutes=5)), (51.622364, -8.886226, BEFORE_END)],
    )
    after = _gpx(
        tmp_path / "day14.gpx",
        [(51.618014, -8.542575, gap_end), (51.62, -8.54, gap_end + timedelta(minutes=5))],
    )
    return before, after


def _geo(*places):
    queue = list(places)
    return lambda lat, lon: queue.pop(0)


def _resolve(tmp_path, *places, attestation=None, gap_end=AFTER_START, dates=("2025-09-19",)):
    before, after = _pair(tmp_path, gap_end)
    return br.resolve_bracket_route(
        before, after, geocode_fn=_geo(*places), footage_dates=list(dates), attestation=attestation
    )


# -- the bracket rule ------------------------------------------------------------------


def test_without_a_word_the_43_hour_gap_names_no_county(tmp_path):
    with pytest.raises(br.BracketRouteRefusedError, match="only on the country"):
        _resolve(tmp_path, CORK, CORK)


def test_a_persons_word_lets_the_county_stand_and_is_kept_on_the_record(tmp_path):
    route = _resolve(tmp_path, CORK, CORK, attestation=WORD)
    assert (route.level, route.label) == ("county", "County Cork, Ireland")
    record = route.to_record()
    assert record["attestation"] == WORD
    assert br.bracket_record_valid(record)
    assert br.recomputed_region(record) == ("county", "County Cork, Ireland")
    assert br.BracketRoute.from_record(record).attestation == WORD


def test_a_gap_inside_the_cap_needs_no_word_and_records_none(tmp_path):
    route = _resolve(
        tmp_path, CORK, CORK, attestation=WORD, gap_end=BEFORE_END + timedelta(hours=10)
    )
    assert route.level == "county"
    assert "attestation" not in route.to_record()


def test_a_word_never_joins_two_counties(tmp_path):
    # Two counties earn the leg on the fixes alone (inside the country cap): the word
    # backs no county claim here and is not kept on the record.
    route = _resolve(tmp_path, CORK, KERRY, attestation=WORD)
    assert (route.level, route.label) == ("counties", "County Cork to County Kerry")
    assert "attestation" not in route.to_record()


def test_a_word_never_stretches_past_72_hours(tmp_path):
    with pytest.raises(br.BracketRouteRefusedError, match="do not bracket one drive"):
        _resolve(tmp_path, CORK, CORK, attestation=WORD, gap_end=BEFORE_END + timedelta(hours=73))


def test_an_empty_word_is_refused(tmp_path):
    with pytest.raises(br.BracketRouteRefusedError, match="attestation"):
        _resolve(tmp_path, CORK, CORK, attestation={**WORD, "statement": " "})


@pytest.mark.parametrize(
    "record, ok",
    [
        ({"label": "County Cork, Ireland", "level": "county", "gap_h": 43.8}, False),
        (
            {
                "label": "County Cork, Ireland",
                "level": "county",
                "gap_h": 43.8,
                "attestation": WORD,
            },
            True,
        ),
        (
            {
                "label": "County Cork, Ireland",
                "level": "county",
                "gap_h": 72.5,
                "attestation": WORD,
            },
            False,
        ),
        (
            {
                "label": "Virginia to Pennsylvania",
                "level": "states",
                "gap_h": 43.8,
                "attestation": WORD,
            },
            False,
        ),
        (
            {
                "label": "Ireland (Sep 19, 2025)",
                "level": "country_dated",
                "gap_h": 50.0,
                "attestation": WORD,
            },
            False,
        ),
        (
            {
                "label": "County Cork, Ireland",
                "level": "county",
                "gap_h": 43.8,
                "attestation": {"by": "x"},
            },
            False,
        ),
    ],
)
def test_only_a_county_or_state_with_a_full_word_is_valid_past_its_cap(record, ok):
    assert br.bracket_record_valid(record) is ok


# -- writing the record into a plan ----------------------------------------------------


def _short(n, **over):
    short = {
        "additional_media": [],
        "consent_hash": "",
        "experiment_arms": {},
        "format": "short",
        "lf_index": 1,
        "media": {
            "codec": "hevc",
            "duration_seconds": 41.0,
            "height": 1920,
            "path": f"/nonexistent/short_{n:02d}.mp4",
            "sha256": f"{n:064x}",
            "size_bytes": 1000,
            "width": 1080,
        },
        "parent_lf_publish_at": "2026-11-20T20:00:00+00:00",
        "parent_lf_video_id": "abcdefghijk",
        "payloads": {
            "facebook": {"description": "Another mile through Ireland. Filmed September 2025."},
            "instagram": {"caption": "Driving through Ireland. Filmed September 2025."},
            "tiktok": {
                "caption": "Taking you through Ireland. Filmed September 2025.",
                "disclose_branded_content": False,
                "disclose_your_brand": False,
                "privacy_level": "SELF_ONLY",
                "title": f"Sep 19, {['1st', '2nd', '3rd'][n - 1]} stretch: 41 seconds, Ireland",
            },
            "youtube": {
                "category": "19",
                "description": "Front-seat view driving through Ireland #Shorts\n\nhttps://youtu.be/abcdefghijk",
                "tags": ["POV driving", "drive", "road trip"],
                "title": f"Sep 19, {['1st', '2nd', '3rd'][n - 1]} stretch: Ireland #Shorts",
            },
        },
        "project_name": PROJECT,
        "recording_date": "2025-09-19",
        "reviewed_plan_hash": "c" * 64,
        "route_record": None,
        "routes": {"selected": ["youtube"]},
        "sampled_regions": ["Ireland"],
        "sampled_roads": [],
        "schedule": {
            "display_timezone": "Europe/Dublin",
            "scheduled_at_utc": "2026-12-04T21:00:00+00:00",
            "scheduled_at_utc_by_platform": {},
        },
        "short_index": n,
    }
    short.update(over)
    return short


def _plan(tmp_path, shorts, side=None):
    (tmp_path / f"{PROJECT}_lf01_youtube.json").write_text(
        json.dumps(side if side is not None else {"location": "To Clonakilty"})
    )
    plan = tmp_path / f"{PROJECT}_publish_plan.json"
    plan.write_text(json.dumps({"shorts": shorts}, sort_keys=True, indent=2) + "\n")
    return plan


def _attest(tmp_path, plan, *places, apply=True):
    before, after = _pair(tmp_path)
    return attest_bracket_place(
        plan,
        before_gpx=before,
        after_gpx=after,
        geocode_fn=_geo(*(places or (CORK, CORK))),
        authorized_by=WORD["by"],
        statement=WORD["statement"],
        now=datetime(2026, 12, 1, 20, 11, 31, tzinfo=timezone.utc),
        apply=apply,
    )


def test_the_fixture_shorts_are_held_for_naming_only_ireland(tmp_path):
    plan = _plan(tmp_path, [_short(1)])
    assert place_label_problem(load_publish_plan(plan).shorts[0]) is not None


def test_attest_then_sync_titles_the_shorts_county_cork_and_they_pass(tmp_path):
    plan = _plan(tmp_path, [_short(1), _short(2), _short(3)])
    result = _attest(tmp_path, plan)
    assert result.written and result.record["label"] == "County Cork, Ireland"
    assert result.record["attestation"]["statement"] == "started around Clonakilty"
    assert (tmp_path / f"{plan.name}.pre-attest").exists()
    side = json.loads((tmp_path / f"{PROJECT}_lf01_youtube.json").read_text())
    assert side["drive_text_inputs"]["bracket_route"] == result.record
    changes = sync_bracket_short_text(plan, apply=True)
    assert [c.status for c in changes] == ["changed"] * 3, [c.reason for c in changes]
    for rec in load_publish_plan(plan).shorts:
        assert "County Cork" in rec.payloads.youtube.title
        assert "Clonakilty" not in rec.payloads.youtube.title
        assert rec.bracket_route == result.record
        assert short_review_refusal(rec) is None
        assert place_label_problem(rec) is None


def test_attest_and_sync_write_where_another_user_owns_the_files(tmp_path, monkeypatch):
    # 2026-12-02: D: is a drvfs mount with uid=1000 (pipeline), so every file there shows
    # pipeline as owner. Run as joe, copy2's permission and time copy raised EPERM after the
    # backup copy and before any replace, so --apply refused with nothing written.
    import errno
    import os

    plan = _plan(tmp_path, [_short(1), _short(2)])
    before = plan.read_text()

    def not_owner(*_a, **_k):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(os, "chmod", not_owner)
    monkeypatch.setattr(os, "utime", not_owner)
    result = _attest(tmp_path, plan)
    assert result.written
    assert (tmp_path / f"{plan.name}.pre-attest").read_text() == before
    assert not list(tmp_path.glob("*.attest-tmp"))
    changes = sync_bracket_short_text(plan, apply=True)
    assert [c.status for c in changes] == ["changed"] * 2, [c.reason for c in changes]
    assert all("County Cork" in r.payloads.youtube.title for r in load_publish_plan(plan).shorts)


def test_dry_run_writes_nothing(tmp_path):
    plan = _plan(tmp_path, [_short(1)])
    before = plan.read_text()
    result = _attest(tmp_path, plan, apply=False)
    assert not result.written
    assert plan.read_text() == before
    assert not list(tmp_path.glob("*.attest-tmp")) and not list(tmp_path.glob("*.pre-attest"))


def test_a_short_with_its_own_measured_county_is_refused(tmp_path):
    plan = _plan(tmp_path, [_short(1), _short(2, sampled_regions=["County Kerry, Ireland"])])
    before = plan.read_text()
    with pytest.raises(AttestRefusedError, match="measured region"):
        _attest(tmp_path, plan)
    assert plan.read_text() == before


def test_a_short_with_a_route_record_is_refused(tmp_path):
    plan = _plan(tmp_path, [_short(1, route_record={"bins": [{"county": "County Cork"}]})])
    with pytest.raises(AttestRefusedError, match="route record"):
        _attest(tmp_path, plan)


def test_an_lf_with_a_different_bracket_is_refused(tmp_path):
    other = {
        "label": "Ireland (Sep 19, 2025)",
        "level": "country_dated",
        "gap_h": 43.8,
        "dated_on": "2025-09-19",
    }
    plan = _plan(
        tmp_path, [_short(1)], side={"location": "x", "drive_text_inputs": {"bracket_route": other}}
    )
    with pytest.raises(AttestRefusedError, match="already holds"):
        _attest(tmp_path, plan)


def _country_bracket(tmp_path, *, after_ts=None, label="Ireland"):
    """The record a render with ``--bracket-gpx`` wrote for the live Clonakilty LF: the
    same two fixes, level country (the 43.8 h gap is past the county cap), no word."""
    after = AFTER_START.timestamp() if after_ts is None else after_ts
    return {
        "label": label,
        "level": "country",
        "gap_h": 43.819,
        "before": {
            "lat": 51.622364,
            "lon": -8.886226,
            "ts": BEFORE_END.timestamp(),
            "source": str(tmp_path / "ireland-2025-09-enhanced-day12.gpx"),
            "time": _iso(BEFORE_END),
        },
        "after": {
            "lat": 51.618014,
            "lon": -8.542575,
            "ts": after,
            "source": str(tmp_path / "ireland-2025-09-enhanced-day13.gpx"),
            "time": _iso(datetime.fromtimestamp(after, timezone.utc)),
        },
        "before_place": CORK,
        "after_place": CORK,
    }


def test_the_word_replaces_the_same_brackets_country_record(tmp_path):
    # Live 2026-12-01: the LF sidecar already held the unattested "Ireland" record over
    # the same two fixes (the GPX files since renamed), and the attest refused.
    old = _country_bracket(tmp_path)
    assert br.bracket_record_valid(old)
    side_path = tmp_path / f"{PROJECT}_lf01_youtube.json"
    plan = _plan(
        tmp_path, [_short(1)], side={"location": "x", "drive_text_inputs": {"bracket_route": old}}
    )
    result = _attest(tmp_path, plan)
    assert result.written and result.record["label"] == "County Cork, Ireland"
    side = json.loads(side_path.read_text())
    assert side["drive_text_inputs"]["bracket_route"] == result.record
    kept = json.loads((tmp_path / f"{side_path.name}.pre-attest").read_text())
    assert kept["drive_text_inputs"]["bracket_route"] == old


@pytest.mark.parametrize(
    "old",
    [
        lambda p: _country_bracket(p, after_ts=AFTER_START.timestamp() + 3600),
        lambda p: _country_bracket(p, label="United Kingdom"),
        lambda p: {
            **_country_bracket(p),
            "level": "county",
            "label": "County Cork, Ireland",
            "gap_h": 10.0,
        },
    ],
    ids=["other-fix", "other-country", "not-country-level"],
)
def test_a_country_record_over_other_fixes_or_levels_still_refuses(tmp_path, old):
    plan = _plan(
        tmp_path,
        [_short(1)],
        side={"location": "x", "drive_text_inputs": {"bracket_route": old(tmp_path)}},
    )
    before = plan.read_text()
    with pytest.raises(AttestRefusedError, match="already holds"):
        _attest(tmp_path, plan)
    assert plan.read_text() == before


def test_fixes_in_two_counties_are_refused(tmp_path):
    plan = _plan(tmp_path, [_short(1)])
    with pytest.raises(AttestRefusedError, match="records only a county or state"):
        _attest(tmp_path, plan, CORK, KERRY)


# -- putting a cancelled Short back -----------------------------------------------------


@pytest.fixture
def conn(tmp_path):
    c = open_queue_db(tmp_path / "q")
    yield c
    c.close()


def _cancelled(conn, idx=1, slot="2026-12-04T21:00:00+00:00", platform="youtube"):
    did = enqueue(
        conn, PROJECT, idx, platform, f"h{idx}", sidecar_path="/x/plan.json", scheduled_at=slot
    )
    assert cancel_delivery(conn, did)
    return did


def _restore(conn, did, problem=None, apply=True, now=NOW):
    record = SimpleNamespace(
        payloads=SimpleNamespace(youtube=SimpleNamespace(title="t")), bracket_route=None
    )
    return restore_cancelled(
        conn,
        did,
        "Joe 2026-12-01 20:11 'Title them County Cork'",
        record_loader=lambda p, i: record,
        place_check=lambda row: problem,
        now=now,
        apply=apply,
    )


def _rows(conn):
    return [tuple(r) for r in conn.execute("SELECT * FROM deliveries ORDER BY id")]


def test_a_cancelled_short_comes_back_at_its_own_slot(conn):
    did = _cancelled(conn)
    ev = _restore(conn, did)
    new = conn.execute("SELECT * FROM deliveries WHERE id=?", (ev["new_id"],)).fetchone()
    assert new["status"] == "queued" and new["recovers_delivery_id"] == did
    assert new["scheduled_at"] == "2026-12-04T21:00:00+00:00"
    old = conn.execute("SELECT status FROM deliveries WHERE id=?", (did,)).fetchone()
    assert old["status"] == "cancelled"
    log = conn.execute("SELECT action FROM response_log ORDER BY id DESC LIMIT 1").fetchone()
    assert log["action"] == "restore_cancelled"
    with pytest.raises(RecoveryRefusedError, match="already recovered"):
        _restore(conn, did)


def test_dry_run_restores_nothing(conn):
    did = _cancelled(conn)
    before = _rows(conn)
    _restore(conn, did, apply=False)
    assert _rows(conn) == before


@pytest.mark.parametrize(
    "setup, match",
    [
        (lambda c: _cancelled(c, platform="instagram"), "YouTube rows only"),
        (lambda c: _cancelled(c, slot="2026-12-01T21:30:00+00:00"), "less than"),
        (
            lambda c: enqueue(
                c, PROJECT, 1, "youtube", "h1", scheduled_at="2026-12-04T21:00:00+00:00"
            ),
            "'queued'",
        ),
    ],
)
def test_restore_refuses_and_writes_nothing(conn, setup, match):
    did = setup(conn)
    before = _rows(conn)
    with pytest.raises(RecoveryRefusedError, match=match):
        _restore(conn, did)
    assert _rows(conn) == before


def test_restore_refuses_a_row_that_reached_youtube(conn):
    did = _cancelled(conn)
    with conn:
        conn.execute("UPDATE deliveries SET platform_upload_id='vid123' WHERE id=?", (did,))
    with pytest.raises(RecoveryRefusedError, match="reached YouTube"):
        _restore(conn, did)


def test_restore_refuses_a_taken_hour(conn):
    did = _cancelled(conn)
    enqueue(conn, "other", 1, "youtube", "o1", scheduled_at="2026-12-04T21:30:00+00:00")
    with pytest.raises(RecoveryRefusedError, match="already holds the YouTube hour"):
        _restore(conn, did)


def test_restore_refuses_a_short_the_place_check_would_still_hold(conn):
    did = _cancelled(conn)
    before = _rows(conn)
    with pytest.raises(RecoveryRefusedError, match="still be held"):
        _restore(conn, did, problem="title names only a country")
    assert _rows(conn) == before
