"""Posts queued or planned before Instagram's 5-hashtag cap are repaired, not refused.

``publishing/instagram_hashtag_repair.py``: the Instagram caption and first comment of
each queued or planned plan are cut to the 5 most specific tags before anything loads
it; everything else stays byte-identical; a second run changes nothing; Facebook,
YouTube and TikTok are never touched; whatever the repair can't fix is still refused.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

from gomoveshift.instagram_hashtags import count_instagram_hashtags
from gomoveshift.pipeline.drive_phases.phase_d import _serialize_publish_plan
from gomoveshift.publishing import instagram_hashtag_repair as repair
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
    TikTokPayload,
    YouTubePayload,
)
from gomoveshift.publishing.queue import enqueue, open_queue_db

PROJECT = "legacy-drive"
NOW = "2026-10-03T12:00:00+00:00"
#: Names what the reel shows: a place-only title is refused at plan time (#911).
TITLE = "Dawn light on the Ridge road"
EIGHT = "#Ridge #POVDriving #RoadTrip #Scenic #Drive #Travel #Explore #Views"
WORDS = "Cresting the ridge at dawn.\nFilmed Sept 2026."
LEGACY_IG = f"{WORDS}\n\n{EIGHT}"
LEGACY_FB = f"{WORDS} {EIGHT}"
YT_DESC = f"Dawn on the ridge. {EIGHT}"
COMMENT = "Full drive: https://youtu.be/x #DawnDrive #Ridge"


def _record(asset: Path) -> ShortPublishRecord:
    at = datetime(2026, 10, 3, 12, 0, tzinfo=timezone.utc)
    return ShortPublishRecord(
        project_name=PROJECT,
        lf_index=1,
        short_index=0,
        media=MediaFingerprint(str(asset), 11, 30.0, 1080, 1920, "h264", "a" * 64),
        schedule=ScheduleWindow(scheduled_at_utc=at, display_timezone="America/New_York"),
        recording_date="2026-09-20",
        sampled_regions=("Ridge",),
        parent_lf_video_id="yt_parent",
        parent_lf_publish_at=at,
        payloads=PlatformPayloads(
            youtube=YouTubePayload(title=TITLE, description="placeholder", category="19"),
            instagram=InstagramPayload(caption="placeholder"),
            facebook=FacebookPayload(description="placeholder"),
            tiktok=TikTokPayload(title=TITLE, privacy_level="SELF_ONLY", caption=LEGACY_FB),
        ),
        consent_hash="c" * 64,
        reviewed_plan_hash="d" * 64,
        routes=RouteSelection(selected=("instagram", "facebook", "youtube")),
        format="short",
    )


def _legacy_sidecar(tmp_path: Path) -> Path:
    """A sidecar as a release before the cap wrote it: 8 tags on Instagram, plus an
    Instagram first comment with 2 more (the writer refuses that today, so the file is
    written as it was then)."""
    asset = tmp_path / "short_000.mp4"
    asset.write_bytes(b"video-bytes")
    raw = json.loads(_serialize_publish_plan(PublishPlan(shorts=(_record(asset),))))
    short = raw["shorts"][0]
    short["payloads"]["instagram"]["caption"] = LEGACY_IG
    short["payloads"]["facebook"]["description"] = LEGACY_FB
    short["payloads"]["youtube"]["description"] = YT_DESC
    short["first_comment_by_platform"] = {"instagram": COMMENT, "facebook": COMMENT}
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


def _queue(conn, path: Path, ig_comment: str = COMMENT, others=("facebook", "youtube")) -> int:
    for platform in others:
        enqueue(conn, PROJECT, 0, platform, "d" * 64, sidecar_path=str(path), scheduled_at=NOW)
    return enqueue(
        conn,
        PROJECT,
        0,
        "instagram",
        "d" * 64,
        sidecar_path=str(path),
        scheduled_at=NOW,
        first_comment_text=ig_comment,
    )


def _short(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["shorts"][0]


def _alerts(conn):
    return [
        a for a in queue_time.alerts(conn, now=NOW) if a["kind"] == "instagram_hashtags_trimmed"
    ]


# --- the boundary --------------------------------------------------------------------


def test_an_eight_tag_queued_item_is_repaired_to_five_and_posts_once(conn, tmp_path):
    from gomoveshift.cli.handlers.dispatch_queue import SidecarRecordLoader
    from gomoveshift.publishing.dispatch import drain_queue
    from gomoveshift.publishing.handlers import build_handlers
    from gomoveshift.instagram_hashtags import (
        InstagramHashtagCapError,
        assert_instagram_hashtags_within_cap,
    )

    from tests.e2e.acceptance_harness import RecordingInstagramAdapter, asset_loader

    class GatedAdapter(RecordingInstagramAdapter):
        """The recording fake behind the adapters' own cap gate."""

        def publish(self, record, **kw):
            assert_instagram_hashtags_within_cap(record.payloads.instagram.caption)
            return super().publish(record, **kw)

    path = _legacy_sidecar(tmp_path)
    delivery = _queue(conn, path, others=())
    with pytest.raises(InstagramHashtagCapError):  # unrepaired, the gate refuses it
        assert_instagram_hashtags_within_cap(_short(path)["payloads"]["instagram"]["caption"])

    report = repair.repair_queue(conn, apply=True, now=NOW)

    caption = _short(path)["payloads"]["instagram"]["caption"]
    assert count_instagram_hashtags(caption) == 5
    assert caption == f"{WORDS}\n\n#Ridge #POVDriving #RoadTrip #Scenic #Drive"
    assert [f.field for f in report.fixed] == ["caption", "plan first comment", "first comment"]
    assert report.fixed[0].dropped == ("#Travel", "#Explore", "#Views")
    assert report.fixed[0].delivery_ids == (delivery,)
    assert not report.unrepaired

    adapter = GatedAdapter()
    loader = SidecarRecordLoader(tmp_path, conn=conn)
    handlers = build_handlers(conn, loader, instagram=(adapter, asset_loader))
    result = drain_queue(conn, handlers, now=NOW)
    assert result.succeeded == 1
    assert len(adapter.calls) == len(adapter.remote_posts) == 1
    assert adapter.calls[0]["caption"] == caption
    assert drain_queue(conn, handlers, now=NOW).succeeded == 0
    assert len(adapter.remote_posts) == 1  # posted once


def test_only_the_dropped_hashtags_change(conn, tmp_path):
    path = _legacy_sidecar(tmp_path)
    before = json.loads(path.read_text(encoding="utf-8"))
    _queue(conn, path)

    repair.repair_queue(conn, apply=True, now=NOW)

    after = json.loads(path.read_text(encoding="utf-8"))
    b, a = before["shorts"][0], after["shorts"][0]
    assert a["payloads"]["instagram"]["caption"].startswith(WORDS + "\n\n")
    # The first comment keeps its words and link; the caption's 5 tags leave no room.
    assert a["first_comment_by_platform"]["instagram"] == "Full drive: https://youtu.be/x"
    b["payloads"]["instagram"]["caption"] = a["payloads"]["instagram"]["caption"]
    b["first_comment_by_platform"]["instagram"] = a["first_comment_by_platform"]["instagram"]
    assert after == before  # nothing else moved, reviewed_plan_hash included
    # The file keeps its own format: the writer's bytes, re-serialized identically.
    assert path.read_text(encoding="utf-8") == json.dumps(after, sort_keys=True, indent=2) + "\n"


def test_facebook_youtube_and_tiktok_are_untouched(conn, tmp_path):
    path = _legacy_sidecar(tmp_path)
    _queue(conn, path)
    fb_row = conn.execute(
        "SELECT first_comment_text FROM deliveries WHERE platform='facebook'"
    ).fetchone()[0]

    repair.repair_queue(conn, apply=True, now=NOW)

    short = _short(path)
    assert short["payloads"]["facebook"]["description"] == LEGACY_FB
    assert short["payloads"]["youtube"]["description"] == YT_DESC
    assert short["payloads"]["tiktok"]["caption"] == LEGACY_FB
    assert short["first_comment_by_platform"]["facebook"] == COMMENT
    assert (
        conn.execute(
            "SELECT first_comment_text FROM deliveries WHERE platform='facebook'"
        ).fetchone()[0]
        == fb_row
    )


def test_the_queued_first_comment_is_cut_to_the_room_the_caption_leaves(conn, tmp_path):
    path = _legacy_sidecar(tmp_path)
    delivery = _queue(conn, path)

    repair.repair_queue(conn, apply=True, now=NOW)

    text = conn.execute(
        "SELECT first_comment_text FROM deliveries WHERE id=?", (delivery,)
    ).fetchone()[0]
    assert text == "Full drive: https://youtu.be/x"


def test_a_second_run_changes_nothing_and_raises_no_second_alert(conn, tmp_path):
    path = _legacy_sidecar(tmp_path)
    _queue(conn, path)
    repair.repair_queue(conn, apply=True, now=NOW)
    once = path.read_bytes()
    rows = conn.execute("SELECT * FROM deliveries ORDER BY id").fetchall()
    logs = conn.execute("SELECT COUNT(*) FROM response_log").fetchone()[0]

    again = repair.repair_queue(conn, apply=True, now=NOW)

    assert not again.fixed and not again.unrepaired
    assert path.read_bytes() == once
    assert [tuple(r) for r in conn.execute("SELECT * FROM deliveries ORDER BY id")] == [
        tuple(r) for r in rows
    ]
    assert conn.execute("SELECT COUNT(*) FROM response_log").fetchone()[0] == logs
    assert len(_alerts(conn)) == 1


def test_one_summary_alert_names_each_item_and_the_tags_dropped_and_is_pushed(conn, tmp_path):
    from gomoveshift.cli.handlers import dispatch_queue

    path = _legacy_sidecar(tmp_path)
    delivery = _queue(conn, path)

    repair.repair_queue(conn, apply=True, now=NOW)

    [alert] = _alerts(conn)
    assert alert["project"] == repair.REPAIR_PROJECT
    assert (
        f"{PROJECT}#0 (delivery {delivery}) caption dropped #Travel #Explore #Views"
        in (alert["reason"])
    )
    assert "first comment dropped #DawnDrive #Ridge" in alert["reason"]
    log = conn.execute("SELECT * FROM response_log WHERE action=?", (repair.LOG_ACTION,)).fetchall()
    assert len(log) == 1 and json.loads(log[0]["reason"])["fixed"][0]["delivery_ids"] == [delivery]
    sent = []
    deliver = Mock(side_effect=lambda *a, **k: sent.append(a) or True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(dispatch_queue.notify, "_deliver", deliver)
        assert dispatch_queue.push_queue_alerts(conn, tmp_path) == 1
        assert dispatch_queue.push_queue_alerts(conn, tmp_path) == 0
    assert len(sent) == 1


def test_a_dry_run_writes_nothing_and_raises_no_alert(conn, tmp_path):
    path = _legacy_sidecar(tmp_path)
    _queue(conn, path)
    before = path.read_bytes()

    report = repair.repair_queue(conn, apply=False, now=NOW)

    assert [f.field for f in report.fixed] == ["caption", "plan first comment", "first comment"]
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("*.ig-hashtag-tmp"))
    assert (
        conn.execute(
            "SELECT first_comment_text FROM deliveries WHERE platform='instagram'"
        ).fetchone()[0]
        == COMMENT
    )
    assert not _alerts(conn)


def test_five_or_fewer_tags_are_never_touched(conn, tmp_path):
    path = _legacy_sidecar(tmp_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["shorts"][0]["payloads"]["instagram"]["caption"] = f"{WORDS} #Ridge #Ridge #A #B #C"
    raw["shorts"][0]["first_comment_by_platform"] = {}
    path.write_text(json.dumps(raw, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    before = path.read_bytes()
    _queue(conn, path, ig_comment="Full drive: https://youtu.be/x")

    report = repair.repair_queue(conn, apply=True, now=NOW)

    assert not report.fixed and not report.unrepaired
    assert path.read_bytes() == before
    assert not _alerts(conn)


# --- what the repair can't fix is still refused ---------------------------------------


def test_an_item_the_repair_cant_parse_is_still_refused_by_the_gate(conn, tmp_path):
    from gomoveshift.cli.handlers.dispatch_queue import SidecarRecordLoader
    from gomoveshift.publishing.enqueue_from_plan import (
        PublishPlanSidecarError,
        enqueue_from_plan_sidecar,
    )
    from gomoveshift.publishing.instagram_adapter import (
        InstagramHashtagCapRefusedError,
        InstagramReelsAdapter,
    )
    from gomoveshift.publishing.plan_io import PublishPlanFormatError

    path = tmp_path / f"{PROJECT}_publish_plan.json"
    path.write_text('{"shorts": [ {"payloads": {"instagram": "' + EIGHT, encoding="utf-8")
    delivery = _queue(conn, path, ig_comment=f"Full drive {EIGHT}")
    before = path.read_bytes()

    report = repair.repair_queue(conn, apply=True, now=NOW)

    assert path.read_bytes() == before
    assert not report.fixed
    assert {u.where.split(" ")[0] for u in report.unrepaired} == {str(path), f"{PROJECT}#0"}
    assert (
        conn.execute(
            "SELECT first_comment_text FROM deliveries WHERE id=?", (delivery,)
        ).fetchone()[0]
        == f"Full drive {EIGHT}"
    )
    [alert] = _alerts(conn)
    assert "Not repaired" in alert["reason"]
    # The gates refuse it exactly as before: the loader, and the adapter before any request.
    with pytest.raises(PublishPlanFormatError):
        SidecarRecordLoader(tmp_path, conn=conn)(PROJECT, 0)
    with pytest.raises(PublishPlanSidecarError):
        enqueue_from_plan_sidecar(conn, path, review=False)
    creds = {"ig_user_id": "1", "page_access_token": "t", "graph_version": "v21.0"}
    session = Mock(post=Mock(side_effect=AssertionError("sent")))
    with pytest.raises(InstagramHashtagCapRefusedError):
        InstagramReelsAdapter(creds, session=session).post_comment("m-1", f"Full drive {EIGHT}")
    session.post.assert_not_called()


def test_a_plan_that_wont_load_once_repaired_is_left_as_it_was(conn, tmp_path):
    path = _legacy_sidecar(tmp_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    del raw["shorts"][0]["media"]  # broken for another reason: the repair can't make it load
    path.write_text(json.dumps(raw, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    before = path.read_bytes()
    _queue(conn, path)

    report = repair.repair_queue(conn, apply=True, now=NOW)

    assert path.read_bytes() == before
    assert not [f for f in report.fixed if f.field != "first comment"]
    assert any("not repairable" in u.reason for u in report.unrepaired)
    assert not list(tmp_path.glob("*.ig-hashtag-tmp"))


# --- the hooks ----------------------------------------------------------------------


def test_enqueue_repairs_a_planned_sidecar_before_it_reads_it(conn, tmp_path, monkeypatch):
    from gomoveshift.publishing import drive_cadence
    from gomoveshift.publishing.enqueue_from_plan import enqueue_from_plan_sidecar

    # The fixture is a drive Short, which the owner's cadence keeps off Instagram; this
    # test is about the hashtag repair, so the drive cap is lifted here.
    monkeypatch.setattr(drive_cadence, "refuses_platform", lambda *a, **k: False)

    path = _legacy_sidecar(tmp_path)

    result = enqueue_from_plan_sidecar(conn, path, review=False)

    assert result.enqueued_count == 3
    assert count_instagram_hashtags(_short(path)["payloads"]["instagram"]["caption"]) == 5
    assert _short(path)["payloads"]["facebook"]["description"] == LEGACY_FB
    ig = conn.execute(
        "SELECT first_comment_text FROM deliveries WHERE platform='instagram'"
    ).fetchone()[0]
    assert ig == "Full drive: https://youtu.be/x"
    [alert] = _alerts(conn)
    assert f"{PROJECT}#0 caption dropped #Travel #Explore #Views" in alert["reason"]


def test_dispatch_runs_the_repair_before_anything_loads_a_sidecar():
    import inspect

    from gomoveshift.cli.handlers import dispatch_queue

    source = inspect.getsource(dispatch_queue._dispatch_queue)
    apply_path = source[source.index("if not routed:") :]
    first = apply_path.index("_run_instagram_hashtag_repair(conn, apply=True)")
    for later in (
        "backfill_first_comment_text(conn)",
        "_run_refusal_rerun(conn)",
        "_run_drive_cadence(conn, apply=True)",
        "_run_queue_repair(conn, config, apply=True)",
        "SidecarRecordLoader(",
    ):
        assert first < apply_path.index(later), later
    dry = source[source.index("if not args.apply:") : source.index("if not routed:")]
    assert "_run_instagram_hashtag_repair(conn, apply=False)" in dry


def test_the_dispatch_hook_is_never_fatal(conn, monkeypatch, capsys):
    from gomoveshift.cli.handlers import dispatch_queue

    monkeypatch.setattr(repair, "repair_queue", Mock(side_effect=RuntimeError("disk")))
    dispatch_queue._run_instagram_hashtag_repair(conn, apply=True)
    assert "IG_HASHTAG_REPAIR skipped (RuntimeError: disk)" in capsys.readouterr().out
