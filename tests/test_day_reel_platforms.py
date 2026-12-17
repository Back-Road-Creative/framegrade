"""A day reel's request may name the platforms it goes to (owner, 2026-12-07, Day 21
after the photos went to Facebook and Instagram by hand: "1 short only").

No ``platforms`` = all three (R10). A list = exactly those, queued, approved and posted
without Facebook or Instagram, with no story for a platform it is not on.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from gomoveshift.publishing import day_reel_gate, day_reels
from gomoveshift.publishing.dispatch import drain_queue
from gomoveshift.publishing.queue import open_queue_db
from tests.test_day_reel_e2e import AT_SLOT, BEFORE_SLOT, RECEIPT, Strict
from tests.test_day_reels import DAY_10, NEXT_SLOT, FakeDrive, _request, _run
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)


# --- the request ----------------------------------------------------------------


def test_a_request_without_platforms_goes_to_all_three():
    assert day_reels.parse_request("r.json", _request()).platforms == day_reels.PLATFORMS


@pytest.mark.parametrize(
    "named, expected",
    [
        (["youtube"], ("youtube",)),
        (["youtube", "facebook"], ("facebook", "youtube")),
        (["instagram", "facebook", "youtube"], day_reels.PLATFORMS),
    ],
)
def test_a_request_names_its_platforms(named, expected):
    request = day_reels.parse_request("r.json", _request(platforms=named))
    assert request.platforms == expected


@pytest.mark.parametrize(
    "bad, needle",
    [
        ([], "platforms"),
        ("youtube", "platforms"),
        (["tiktok"], "tiktok"),
        (["youtube", "Youtube"], "Youtube"),
        (["youtube", "youtube"], "youtube"),
        ([1], "1"),
        (None, "platforms"),
    ],
)
def test_a_bad_platforms_list_is_refused_naming_the_value(bad, needle):
    with pytest.raises(ValueError, match="platforms") as caught:
        day_reels.parse_request("r.json", _request(platforms=bad))
    assert needle in str(caught.value)


def test_a_bad_platforms_list_queues_nothing(tmp_path):
    drive = FakeDrive({"day10.json": _request(platforms=["tiktok"])})
    outcomes, calls = _run(tmp_path, drive)
    assert [o.state for o in outcomes] == ["refused"]
    assert "tiktok" in outcomes[0].reason
    assert calls == []
    conn = open_queue_db(tmp_path / "queue")
    assert conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0] == 0


# --- queued rows ----------------------------------------------------------------


def _queued(tmp_path, **over):
    outcomes, _ = _run(tmp_path, FakeDrive({"day10.json": _request(**over)}))
    assert [o.state for o in outcomes] == ["enqueued"], outcomes
    conn = open_queue_db(tmp_path / "queue")
    rows = [dict(r) for r in conn.execute("SELECT * FROM deliveries ORDER BY id")]
    return conn, rows


def test_a_youtube_only_reel_queues_one_row_and_keeps_its_slot(tmp_path):
    conn, rows = _queued(tmp_path, platforms=["youtube"])
    assert [r["platform"] for r in rows] == ["youtube"]
    assert {r["scheduled_at"] for r in rows} == {NEXT_SLOT}, "same slot as a full reel"
    record = json.loads(open(rows[0]["sidecar_path"]).read())["shorts"][0]
    assert record["routes"]["selected"] == ["youtube"]
    assert record["payloads"]["facebook"] is None and record["payloads"]["instagram"] is None
    assert record["first_comment_by_platform"] == {"youtube": "Wed 25 Nov 2026 in full: " + DAY_10}


def test_a_named_pair_queues_only_that_pair(tmp_path):
    _, rows = _queued(tmp_path, platforms=["facebook", "youtube"])
    assert [r["platform"] for r in rows] == ["facebook", "youtube"]


def test_a_request_with_no_platforms_still_queues_all_three(tmp_path):
    _, rows = _queued(tmp_path)
    assert [r["platform"] for r in rows] == ["facebook", "instagram", "youtube"]


# --- approval and posting -------------------------------------------------------


def test_a_youtube_only_reel_is_approved_and_posts_once_to_youtube(tmp_path):
    conn, rows = _queued(tmp_path, platforms=["youtube"])
    project = rows[0]["project_name"]
    sha = day_reel_gate.render_sha256(rows[0])
    assert day_reel_gate.owner_problem(conn, project)[0] == "not_approved"
    day_reel_gate.approve(conn, project, media_sha256=sha, evidence=RECEIPT, now=BEFORE_SLOT)
    assert day_reel_gate.owner_problem(conn, project) is None
    youtube = Strict("youtube upload", None)
    handlers = {
        "youtube": lambda row: youtube(row["platform"]),
        "facebook": lambda row: pytest.fail("facebook must not be called"),
        "instagram": lambda row: pytest.fail("instagram must not be called"),
    }
    result = drain_queue(
        conn,
        handlers,
        now=AT_SLOT,
        reel_live_lookup=lambda platform, row, record: None,
        reel_day_public=lambda link: True,
        reel_slot_for=Strict("late slot finder"),
    )
    assert result.held_day_reel == 0
    assert len(youtube.calls) == 1


def test_a_full_reel_missing_a_platform_is_still_held(tmp_path):
    conn, rows = _queued(tmp_path)
    conn.execute("DELETE FROM deliveries WHERE platform='instagram'")
    conn.commit()
    code, why = day_reel_gate.owner_problem(conn, rows[0]["project_name"])
    assert code == "not_on_all_three" and "instagram" in why


# --- hand-over ------------------------------------------------------------------


def test_the_local_drop_writes_platforms_only_when_named(tmp_path):
    reel = tmp_path / "reel.mp4"
    reel.write_bytes(b"reel")
    kwargs = dict(
        caption="Up on Peakeen Ridge. #Ireland #CountyCork",
        recording_date="2026-11-25",
        journal_url=DAY_10,
    )
    named = day_reels.drop_local_request(
        tmp_path / "a", reel, reel_id="ireland-2026-11-day10", platforms=["youtube"], **kwargs
    )
    assert json.loads(named.read_text())["platforms"] == ["youtube"]
    plain = day_reels.drop_local_request(
        tmp_path / "b", reel, reel_id="ireland-2026-11-day10", **kwargs
    )
    assert "platforms" not in json.loads(plain.read_text())
    with pytest.raises(ValueError, match="tiktok"):
        day_reels.drop_local_request(
            tmp_path / "c", reel, reel_id="ireland-2026-11-day10", platforms=["tiktok"], **kwargs
        )
    assert not (tmp_path / "c" / "ireland-2026-11-day10.json").exists()


def test_journal_day_parser_takes_a_repeatable_reel_platform(tmp_path):
    from gomoveshift.cli.parser import _build_parser

    base = ["journal-day", str(tmp_path), "--notes", "n.txt"]
    a = _build_parser().parse_args(base + ["--reel-platform", "youtube"])
    assert a.reel_platform == ["youtube"]
    b = _build_parser().parse_args(
        base + ["--reel-platform", "youtube", "--reel-platform", "facebook"]
    )
    assert b.reel_platform == ["youtube", "facebook"]
    assert _build_parser().parse_args(base).reel_platform is None
    with pytest.raises(SystemExit):
        _build_parser().parse_args(base + ["--reel-platform", "tiktok"])


def test_a_handed_over_reel_carries_its_platforms(tmp_path, monkeypatch):
    from gomoveshift.cli.handlers import day_reels as dr_cli
    from gomoveshift.cli.handlers import journal_day as jd
    from gomoveshift.journal_day import build

    out = tmp_path / "out"
    out.mkdir()
    (out / "captions.json").write_text(json.dumps({"instagram": {"caption": "Day 21."}}))
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"reel")
    inbox = tmp_path / "inbox"
    monkeypatch.setattr(dr_cli, "local_inbox_dir", lambda: inbox)
    args = SimpleNamespace(
        trip="ireland-2026-11",
        day=21,
        reel_video=video,
        reel_title=None,
        recording_date="2026-12-06",
        no_used_ledger=True,
        reel_platform=["youtube"],
    )
    from tests._reel_preview_helpers import preview_reel

    preview_reel(args, out)  # the hand-over needs the finished reel previewed
    assert jd._hand_over_reel(build, args, out) == 0
    doc = json.loads((inbox / "ireland-2026-11-day21.json").read_text())
    assert doc["platforms"] == ["youtube"]


# --- stories --------------------------------------------------------------------


def test_a_youtube_only_reel_gets_no_story(tmp_path):
    from gomoveshift.cli.handlers import dispatch_queue
    from gomoveshift.publishing.queue import enqueue

    conn = open_queue_db(tmp_path)
    enqueue(conn, "day-reel-abc", 1, "youtube", "Hyoutube", first_comment_text=None)
    live = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    conn.execute(
        "UPDATE deliveries SET status='published', platform_post_id='yt1', published_at=?, "
        "sidecar_path='plan.json'",
        (live,),
    )
    conn.commit()

    def no_plan(_):
        pytest.fail("no plan is read for a reel with no Facebook or Instagram post")

    assert dispatch_queue._reel_story_contents(conn, no_plan) == []
