"""A reel already live with a place-only title gets a retitle worklist row, never a platform call.

2026-12-06/07: reels published before the reel-title rule (#911) are live titled "County
Donegal" or "Feb 21, 2nd stretch: Colleton County ...". ``lead_repair.repair_queue`` fixes a
queued reel before its slot and says "a post already live keeps the text it went out
with"; ``lead_repair.live_lead_worklist`` reads the published YouTube rows and builds
``tools.retitle_apply`` worklist rows (the audited tool that snapshots, reads back and
writes the revert CSV). A drive Short gets the drive lead; an asset reel never gets
"Driving through" and is named unfixable unless the owner's notes name a feature.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from gomoveshift.pipeline.drive_phases.phase_d import _serialize_publish_plan
from gomoveshift.publishing import lead_repair as repair
from gomoveshift.publishing.models import (
    MediaFingerprint,
    PlatformPayloads,
    PublishPlan,
    RouteSelection,
    ScheduleWindow,
    ShortPublishRecord,
    YouTubePayload,
)
from gomoveshift.publishing.queue import enqueue, open_queue_db
from gomoveshift.reel_title import lead_problem
from tools import retitle_apply, retitle_worklist

NOW = "2026-12-07T12:00:00+00:00"
DRIVE = "sc-2026-02-21-ace-basin"
ASSET = "asset:92dc876b"
DRIVE_OLD = "Feb 21, 2nd stretch: Colleton County #ColletonCounty #POVDriving"
ASSET_OLD = "County Donegal"


def _no_review(_record) -> None:
    return None


def _sidecar(
    tmp_path: Path,
    project: str,
    title: str,
    regions=(),
    description="A drive #ColletonCounty #POVDriving",
) -> Path:
    at = datetime(2026, 11, 13, 21, 0, tzinfo=timezone.utc)
    media = tmp_path / f"{project.replace(':', '_')}.mp4"
    media.write_bytes(b"video-bytes")
    record = ShortPublishRecord(
        project_name=project,
        lf_index=1,
        short_index=0,
        media=MediaFingerprint(str(media), 11, 30.0, 1080, 1920, "h264", "a" * 64),
        schedule=ScheduleWindow(scheduled_at_utc=at, display_timezone="America/New_York"),
        recording_date="2026-02-21",
        sampled_regions=tuple(regions),
        parent_lf_video_id="yt_parent",
        parent_lf_publish_at=at,
        payloads=PlatformPayloads(
            youtube=YouTubePayload(
                title="placeholder",
                description=description,
                category="19",
            )
        ),
        consent_hash="c" * 64,
        reviewed_plan_hash="d" * 64,
        routes=RouteSelection(selected=("youtube",)),
        format="short",
    )
    raw = json.loads(_serialize_publish_plan(PublishPlan(shorts=(record,))))
    raw["shorts"][0]["payloads"]["youtube"]["title"] = title
    path = tmp_path / f"{project.replace(':', '_')}_publish_plan.json"
    path.write_text(json.dumps(raw, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def conn(tmp_path):
    c = open_queue_db(tmp_path / "queue")
    try:
        yield c
    finally:
        c.close()


def _row(conn, project, path, *, platform="youtube", status="published", video="vid0000001"):
    did = enqueue(conn, project, 0, platform, "d" * 64, sidecar_path=str(path), scheduled_at=NOW)
    conn.execute(
        "UPDATE deliveries SET status=?, platform_upload_id=? WHERE id=?", (status, video, did)
    )
    conn.commit()
    return did


def test_a_published_drive_short_gets_the_drive_lead(conn, tmp_path):
    path = _sidecar(tmp_path, DRIVE, DRIVE_OLD, regions=("Colleton County, South Carolina",))
    _row(conn, DRIVE, path, video="xmgnZBsYnig")
    report = repair.live_lead_worklist(conn, review=_no_review)
    assert report.unfixable == []
    (row,) = report.rows
    assert row["video_id"] == "xmgnZBsYnig"
    assert row["current_title"] == DRIVE_OLD
    assert row["reason"] == "place-only-lead" == repair.PLACE_ONLY_REASON
    assert row["platform"] == "youtube"
    assert row["suggested_title"].startswith("Feb 21, 2nd stretch: Driving through Colleton County")
    assert lead_problem(row["suggested_title"], ["Colleton County"]) is None
    assert list(row) == retitle_worklist.FIELDNAMES
    # the evidence record is one retitle_apply accepts for this title
    assert retitle_apply.evidence_issues(row) == []
    assert retitle_apply.evaluate_row(row) == []


def test_an_asset_reel_with_no_feature_is_unfixable_not_a_drive(conn, tmp_path):
    path = _sidecar(tmp_path, ASSET, ASSET_OLD)
    _row(conn, ASSET, path, video="Q56Brpu86Jg")
    report = repair.live_lead_worklist(conn, review=_no_review)
    assert report.rows == []
    (item,) = report.unfixable
    assert "Q56Brpu86Jg" in item.where
    assert "feature" in item.reason


def test_an_asset_reel_with_a_notes_feature_gets_the_feature_lead(conn, tmp_path):
    path = _sidecar(tmp_path, ASSET, ASSET_OLD)
    _row(conn, ASSET, path, video="Q56Brpu86Jg")
    report = repair.live_lead_worklist(
        conn, notes={ASSET: ["Cows crossing the road"]}, review=_no_review
    )
    assert report.unfixable == []
    (row,) = report.rows
    assert row["suggested_title"] == "Cows crossing the road, County Donegal"
    assert "Driving through" not in row["suggested_title"]
    assert lead_problem(row["suggested_title"]) is None
    assert retitle_apply.evidence_issues(row) == []


def test_an_unreadable_sidecar_is_reported_not_skipped(conn, tmp_path):
    _row(conn, DRIVE, tmp_path / "gone_publish_plan.json")
    bad = tmp_path / "bad_publish_plan.json"
    bad.write_text("{not json", encoding="utf-8")
    _row(conn, "other", bad, video="vid0000002")
    report = repair.live_lead_worklist(conn, review=_no_review)
    assert report.rows == []
    assert len(report.unfixable) == 2
    assert all("unreadable" in u.reason for u in report.unfixable)


def test_queued_rows_and_good_titles_are_ignored(conn, tmp_path):
    path = _sidecar(tmp_path, DRIVE, DRIVE_OLD, regions=("Colleton County, South Carolina",))
    _row(conn, DRIVE, path, status="queued")
    good = _sidecar(tmp_path, ASSET, "Cows crossing the road, County Donegal")
    _row(conn, ASSET, good, video="vid0000003")
    report = repair.live_lead_worklist(conn, review=_no_review)
    assert report.rows == [] and report.unfixable == []


def test_a_title_the_youtube_review_refuses_is_unfixable(conn, tmp_path):
    path = _sidecar(tmp_path, DRIVE, DRIVE_OLD, regions=("Colleton County, South Carolina",))
    _row(conn, DRIVE, path, video="xmgnZBsYnig")
    report = repair.live_lead_worklist(conn, review=lambda _r: "the review says no")
    assert report.rows == []
    assert "the review says no" in report.unfixable[0].reason


def test_a_published_instagram_reel_is_listed_as_not_supported(conn, tmp_path):
    path = _sidecar(tmp_path, DRIVE, DRIVE_OLD, regions=("Colleton County, South Carolina",))
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["shorts"][0]["payloads"]["instagram"] = {"caption": "County Donegal #Shorts"}
    path.write_text(json.dumps(raw), encoding="utf-8")
    _row(conn, DRIVE, path, platform="instagram", video="")
    report = repair.live_lead_worklist(conn, review=_no_review)
    assert report.rows == []
    (item,) = report.instagram
    assert "caption edit not supported" in item.reason


def test_evaluate_row_refuses_a_place_only_suggestion():
    row = {
        "video_id": "v",
        "current_title": "County Donegal",
        "reason": "place-only-lead",
        "suggested_title": "County Donegal",
        "platform": "youtube",
    }
    assert any("names only a place" in i for i in retitle_apply.evaluate_row(row))
    ok = dict(row, suggested_title="Cows crossing the road, County Donegal")
    assert retitle_apply.evaluate_row(ok) == []
    other = dict(row, reason="county-only", suggested_title="County Donegal")
    assert not any("names only a place" in i for i in retitle_apply.evaluate_row(other))


def test_the_cli_writes_the_csv_and_names_the_unfixable(tmp_path, capsys, monkeypatch):
    import csv

    monkeypatch.setattr(repair, "_default_review", _no_review)
    from types import SimpleNamespace

    from gomoveshift.cli.handlers.queue_live_lead import cmd_live_lead_worklist

    seo = tmp_path / "seo"
    c = open_queue_db(seo)
    try:
        path = _sidecar(tmp_path, DRIVE, DRIVE_OLD, regions=("Colleton County, South Carolina",))
        _row(c, DRIVE, path, video="xmgnZBsYnig")
        _row(c, ASSET, _sidecar(tmp_path, ASSET, ASSET_OLD), video="Q56Brpu86Jg")
    finally:
        c.close()
    out = tmp_path / "worklist.csv"
    args = SimpleNamespace(out=out, notes=None)
    assert cmd_live_lead_worklist(args, SimpleNamespace(seo=SimpleNamespace(storage_path=seo))) == 0
    rows = list(csv.DictReader(out.open(newline="", encoding="utf-8")))
    assert [r["video_id"] for r in rows] == ["xmgnZBsYnig"]
    assert list(rows[0]) == retitle_worklist.FIELDNAMES
    text = capsys.readouterr().out
    assert "1 retitle row(s)" in text and "unfixable: delivery" in text and "Q56Brpu86Jg" in text


# 2026-12-08 live run: 13 of 49 suggestions ran past YouTube's 100-character title limit
# ("Feb 24, 5th stretch: 38 seconds, Driving through Transylvania County #Transylvania...",
# 115) and the review refused them. The drive lead is added words, so the closing
# hashtags give way, left to right, keeping each one that still fits.

LONG_OLD = (
    "Feb 21, 5th stretch: 38 seconds, Colleton County "
    "#ColletonCounty #SouthCarolinaLowcountry #POVDriving"
)


def test_a_retitle_past_the_title_limit_drops_closing_hashtags_until_it_fits():
    new = repair.retitle(LONG_OLD, ["Colleton County"], max_len=100)
    assert new == (
        "Feb 21, 5th stretch: 38 seconds, Driving through Colleton County "
        "#ColletonCounty #POVDriving"
    )
    assert len(repair.retitle(LONG_OLD, ["Colleton County"])) > 100  # the case is real


def test_a_retitle_whose_words_alone_are_past_the_limit_is_none():
    assert repair.retitle("Colleton County " + "x" * 90, ["Colleton County"], max_len=100) is None


def test_a_published_long_title_gets_a_suggestion_youtube_accepts(conn, tmp_path):
    path = _sidecar(
        tmp_path,
        DRIVE,
        LONG_OLD,
        regions=("Colleton County, South Carolina",),
        description="A drive #ColletonCounty #SouthCarolinaLowcountry #POVDriving",
    )
    _row(conn, DRIVE, path, video="xmgnZBsYnig")
    (row,) = repair.live_lead_worklist(conn, review=_no_review).rows
    assert len(row["suggested_title"]) <= 100
    assert row["suggested_title"].endswith("#ColletonCounty #POVDriving")


def test_a_row_carries_the_plan_description_the_hashtag_gate_checks(conn, tmp_path):
    path = _sidecar(tmp_path, DRIVE, DRIVE_OLD, regions=("Colleton County, South Carolina",))
    _row(conn, DRIVE, path, video="xmgnZBsYnig")
    (row,) = repair.live_lead_worklist(conn, review=_no_review).rows
    assert row["plan_description"] == "A drive #ColletonCounty #POVDriving"
    assert retitle_apply.hashtag_issues(row, "Drive through Colleton County") == []
