"""A queued reel whose lead names only a place is re-titled before its slot, not held.

2026-12-07: six queued reels (409-412, recovery rows titled "Sep 19, 3rd stretch: County
Cork, on a Friday"; 437/438, an asset reel titled "Sep 17, 1st stretch: County Cork")
were held at every pass by the reel-title hold (#911). The nightly ``sync-short-text``
refuses recovery rows and never reads asset reels, so nothing could fix them before
their slots passed. ``publishing/lead_repair.py`` now rewrites such a lead with the
generator's own drive lead ("Driving through County Cork") at the start of each
dispatch pass, only when the result passes the reel-title rule, the YouTube review and
every plan gate; anything it can't fix stays held and is named.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from gomoveshift.pipeline.drive_phases.phase_d import _serialize_publish_plan
from gomoveshift.publishing import lead_repair as repair
from gomoveshift.publishing import queue_time
from gomoveshift.publishing.models import (
    FacebookPayload,
    InstagramPayload,
    MediaFingerprint,
    PlatformPayloads,
    PublishPlan,
    RouteSelection,
    ScheduleWindow,
    ShortPublishRecord,
    YouTubePayload,
)
from gomoveshift.publishing.plan_io import load_publish_plan
from gomoveshift.publishing.queue import enqueue, open_queue_db
from gomoveshift.reel_title import record_problem

PROJECT = "ireland-2025-09-19-early-clonakilty"
NOW = "2026-12-07T12:00:00+00:00"
OLD_TITLE = "Sep 19, 3rd stretch: County Cork, on a Friday #POVDriving #Shorts"
NEW_TITLE = "Sep 19, 3rd stretch: Driving through County Cork, on a Friday #POVDriving #Shorts"
OLD_IG = "Sep 19, 3rd stretch: County Cork\n\nDashboard view of the drive #Shorts #CountyCork"
NEW_IG = (
    "Sep 19, 3rd stretch: Driving through County Cork\n\n"
    "Dashboard view of the drive #Shorts #CountyCork"
)
OLD_FB = "Sep 19, 3rd stretch: 38 seconds, County Cork\n\nhttps://youtu.be/x"
NEW_FB = "Sep 19, 3rd stretch: 38 seconds, Driving through County Cork\n\nhttps://youtu.be/x"
YT_DESC = "POV Pt.3: driving through County Cork, Ireland #Shorts #POVDriving\n\nhttps://youtu.be/x"


def _record(asset: Path) -> ShortPublishRecord:
    at = datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)
    return ShortPublishRecord(
        project_name=PROJECT,
        lf_index=1,
        short_index=3,
        media=MediaFingerprint(str(asset), 11, 30.0, 1080, 1920, "h264", "a" * 64),
        schedule=ScheduleWindow(scheduled_at_utc=at, display_timezone="Europe/Dublin"),
        recording_date="2025-09-19",
        sampled_regions=("County Cork, Ireland",),
        parent_lf_video_id="yt_parent",
        parent_lf_publish_at=at,
        payloads=PlatformPayloads(
            youtube=YouTubePayload(title=NEW_TITLE, description=YT_DESC, category="19"),
            instagram=InstagramPayload(caption=NEW_IG),
            facebook=FacebookPayload(description=NEW_FB),
        ),
        consent_hash="c" * 64,
        reviewed_plan_hash="d" * 64,
        routes=RouteSelection(selected=("instagram", "facebook", "youtube")),
        format="short",
    )


def _sidecar(tmp_path: Path, title: str = OLD_TITLE) -> Path:
    """A sidecar as it was queued before the reel-title rule: every lead place-only."""
    asset = tmp_path / "short_03.mp4"
    asset.write_bytes(b"video-bytes")
    raw = json.loads(_serialize_publish_plan(PublishPlan(shorts=(_record(asset),))))
    payloads = raw["shorts"][0]["payloads"]
    payloads["youtube"]["title"] = title
    payloads["instagram"]["caption"] = OLD_IG
    payloads["facebook"]["description"] = OLD_FB
    path = tmp_path / f"{PROJECT}_publish_plan.json"
    path.write_text(json.dumps(raw, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def conn(tmp_path):
    c = open_queue_db(tmp_path / "queue")
    try:
        yield c
    finally:
        c.close()


def _queue(conn, path: Path, platforms=("youtube", "instagram", "facebook")) -> dict:
    return {
        p: enqueue(conn, PROJECT, 3, p, "d" * 64, sidecar_path=str(path), scheduled_at=NOW)
        for p in platforms
    }


def _payloads(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["shorts"][0]["payloads"]


def _no_review(_record) -> None:
    return None


def _alerts(conn):
    return [a for a in queue_time.alerts(conn, now=NOW) if a["kind"] == queue_time.LEADS_RETITLED]


def test_a_place_only_queued_reel_is_retitled_with_the_drive_lead(conn, tmp_path):
    path = _sidecar(tmp_path)
    ids = _queue(conn, path)
    before = json.loads(path.read_text(encoding="utf-8"))

    report = repair.repair_queue(conn, apply=True, now=NOW, review=_no_review)

    after = json.loads(path.read_text(encoding="utf-8"))
    payloads = after["shorts"][0]["payloads"]
    assert payloads["youtube"]["title"] == NEW_TITLE
    assert payloads["instagram"]["caption"] == NEW_IG
    assert payloads["facebook"]["description"] == NEW_FB
    assert payloads["youtube"]["description"] == YT_DESC  # already names the drive
    assert after["shorts"][0]["reviewed_plan_hash"] == before["shorts"][0]["reviewed_plan_hash"]
    record = load_publish_plan(path).shorts[0]
    assert record_problem(record) is None
    assert {f.field for f in report.fixed} == {"YouTube title", "Instagram", "Facebook"}
    assert {i for f in report.fixed for i in f.delivery_ids} == set(ids.values())
    assert [f for f in report.fixed if f.field == "YouTube title"][0].new == NEW_TITLE
    assert len(_alerts(conn)) == 1
    assert "Driving through County Cork" in _alerts(conn)[0]["reason"]

    again = repair.repair_queue(conn, apply=True, now=NOW, review=_no_review)
    assert again.fixed == [] and again.unrepaired == []


def test_a_dry_run_names_the_new_titles_and_writes_nothing(conn, tmp_path):
    path = _sidecar(tmp_path)
    _queue(conn, path)
    original = path.read_bytes()

    report = repair.repair_queue(conn, apply=False, now=NOW, review=_no_review)

    assert path.read_bytes() == original
    assert not list(tmp_path.glob("*.tmp"))
    assert _alerts(conn) == []
    assert any(NEW_TITLE in line for line in report.lines())


def test_a_recovery_row_is_retitled_too(conn, tmp_path):
    """The nightly sync refuses recovery rows; this pass is what reaches them."""
    path = _sidecar(tmp_path)
    ids = _queue(conn, path, platforms=("youtube",))
    conn.execute("UPDATE deliveries SET recovers_delivery_id=364 WHERE id=?", (ids["youtube"],))
    conn.commit()

    repair.repair_queue(conn, apply=True, now=NOW, review=_no_review)

    assert _payloads(path)["youtube"]["title"] == NEW_TITLE


def test_only_platforms_still_queued_are_rewritten(conn, tmp_path):
    """A post already live keeps the text it went out with."""
    path = _sidecar(tmp_path)
    ids = _queue(conn, path)
    conn.execute("UPDATE deliveries SET status='published' WHERE id=?", (ids["youtube"],))
    conn.commit()

    repair.repair_queue(conn, apply=True, now=NOW, review=_no_review)

    payloads = _payloads(path)
    assert payloads["youtube"]["title"] == OLD_TITLE
    assert payloads["instagram"]["caption"] == NEW_IG


def test_a_lead_naming_only_a_country_is_left_held_and_named(conn, tmp_path):
    """A rewrite naming only a country ("Driving through Ireland") is never written."""
    path = _sidecar(tmp_path, title="Sep 19, 3rd stretch: Ireland")
    _queue(conn, path, platforms=("youtube",))
    original = path.read_bytes()

    report = repair.repair_queue(conn, apply=True, now=NOW, review=_no_review)

    assert path.read_bytes() == original
    assert report.fixed == []
    assert [u.where for u in report.unrepaired] == [f"{PROJECT}#3 YouTube title"]


def test_a_rewrite_the_youtube_review_refuses_is_not_written(conn, tmp_path):
    path = _sidecar(tmp_path)
    _queue(conn, path, platforms=("youtube",))
    original = path.read_bytes()

    report = repair.repair_queue(
        conn, apply=True, now=NOW, review=lambda _r: "title place not backed"
    )

    assert path.read_bytes() == original
    assert report.fixed == []
    assert "title place not backed" in report.unrepaired[0].reason


def test_a_reel_with_a_good_lead_is_never_touched(conn, tmp_path):
    path = _sidecar(tmp_path, title=NEW_TITLE)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["shorts"][0]["payloads"]["instagram"]["caption"] = NEW_IG
    raw["shorts"][0]["payloads"]["facebook"]["description"] = NEW_FB
    path.write_text(json.dumps(raw, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    _queue(conn, path)
    original = path.read_bytes()

    report = repair.repair_queue(conn, apply=True, now=NOW, review=_no_review)

    assert path.read_bytes() == original
    assert report.fixed == [] and report.unrepaired == []


def test_the_dispatch_pass_runs_the_repair_and_never_fails_on_it(monkeypatch, capsys):
    from gomoveshift.cli.handlers import dispatch_queue

    def broken(conn, *, apply):
        raise RuntimeError("disk gone")

    monkeypatch.setattr(repair, "repair_queue", broken)
    dispatch_queue._run_lead_repair(object(), apply=True)
    assert "LEAD_REPAIR skipped (RuntimeError: disk gone)" in capsys.readouterr().out
