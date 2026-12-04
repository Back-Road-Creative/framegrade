"""One approval per day, and no failure that waits silently (PR 791, follow-up 3).

The owner approves the day once (on the day page, or in a chat whose words are
recorded) and that approval covers the day's photo post and its reel. So the reel is
rendered and queued as soon as its inputs exist, before the photo post is live; only
its slot waits. Every way the reel can still miss -- a photo post time that can't be
read, a day left a draft, a re-render, a paused platform, a late release, a backlog
throttle -- is said when it happens, never first at the slot.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from gomoveshift.publishing import day_reel_gate, day_reel_schedule, day_reels, queue_time
from gomoveshift.publishing.dispatch import drain_queue
from gomoveshift.publishing.queue import enqueue, open_queue_db
from tests.test_day_reel_e2e import PROJECT, Strict, World, _all
from tests.test_day_reels import CADENCE, DAY_10, FakeDrive, _request, _run
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)

UTC = timezone.utc
#: The reel is rendered at 23:00 UTC; the day's photo post is not live yet.
RENDERED_AT = "2026-11-25T23:00:00+00:00"
#: The photo post goes live the next morning, 09:10 UTC: the reel's slot is 12:10 or later.
PHOTO_LIVE = datetime(2026, 11, 26, 9, 10, tzinfo=UTC)
BOOKED = "2026-11-26T18:00:00+00:00"
DAY_PAGE = "day page receipt (test)"


def _conn(tmp_path):
    return open_queue_db(tmp_path / "queue")


def _rows(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM deliveries ORDER BY id")]


def _alerts(conn, now, kinds=None):
    return queue_time.alerts(conn, now=now, kinds=kinds, prune=False)


# --- 1. approve the reel with the day ---------------------------------------------


def test_one_approval_covers_the_day_and_its_reel_rendered_before_the_photo_post(tmp_path):
    # The reel renders before the day's photo post is live: nothing to come back for.
    drive = FakeDrive({"day10.json": _request()})
    outcomes, calls = _run(tmp_path, drive, photo_post_live=lambda link: None)
    assert [o.state for o in outcomes] == ["enqueued"], outcomes[0].reason
    assert calls and "its slot waits for the day's photo post" in outcomes[0].reason
    conn = _conn(tmp_path)
    try:
        rows = _rows(conn)
        sha = day_reel_gate.render_sha256(rows[0])
        # The owner's one approval of the day, given now, covers this render.
        day_reel_gate.approve(
            conn, PROJECT, media_sha256=sha, evidence=DAY_PAGE, now="2026-11-25T23:30:00+00:00"
        )
        [reel] = day_reel_gate.pending(conn, now="2026-11-25T23:30:00+00:00")
        assert reel["state"] == "approved" and reel["slot_at"] is None
        assert "waits for the day's photo post" in reel["hold_reason"]
        # Its placeholder time comes and goes: held, never posted, no missed-slot alarm.
        placeholder = rows[0]["scheduled_at"]
        result = drain_queue(
            conn,
            {p: Strict(f"{p} upload") for p in day_reel_gate.PLATFORMS},
            now=placeholder,
            reel_live_lookup=Strict("live"),
            reel_day_public=Strict("site"),
            reel_slot_for=Strict("late slot finder"),
        )
        assert result.held_day_reel == 3 and result.attempted == 0
        assert queue_time.after_drain(conn, placeholder, before=[], errors=result.errors) == []
        # The photo post goes live: the dispatch pass books the slot, 3 h on, at a slot.
        find = day_reel_schedule.booking_slot_finder(
            photo_live=lambda link: PHOTO_LIVE, cadence=lambda: CADENCE
        )
        [line] = queue_time.book_day_reels(conn, "2026-11-26T09:15:00+00:00", find)
        assert "booked" in line and {r["scheduled_at"] for r in _rows(conn)} == {BOOKED}
        # At that slot it posts on all three with the approval it already has.
        uploads = {p: Strict(f"{p} upload", None) for p in day_reel_gate.PLATFORMS}
        result = drain_queue(
            conn,
            {p: (lambda row, u=u: u(row["platform"])) for p, u in uploads.items()},
            now="2026-11-26T18:00:30+00:00",
            reel_live_lookup=lambda platform, row, record: None,
            reel_day_public=Strict("site", *_all(True)),
            reel_slot_for=Strict("late slot finder"),
        )
        assert result.succeeded == 3, result.errors
        assert day_reel_gate.slot_basis(conn, PROJECT)["basis"] == "spool"
    finally:
        conn.close()


#: The day's own Approve on the day page (or the email's Approve button), as the media
#: bridge verified it: its two signed receipts, the day's Facebook and Instagram posts.
DAY_APPROVE = (
    "day page ireland-2026-11-10: signed day approve at 1764144000 by owner@example.com "
    "(receipts sha256 " + "c" * 64 + ", " + "d" * 64 + ")"
)


def _day_cli(tmp_path, *argv, capsys=None):
    from tests.test_day_reel_e2e import _cli

    return _cli(None, tmp_path, "record-approval", "--from-day-approval", *argv)


def test_the_days_one_approve_approves_its_reel_with_no_second_tap(tmp_path, capsys):
    _run(tmp_path, FakeDrive({"day10.json": _request()}), photo_post_live=lambda link: None)
    conn = _conn(tmp_path)
    sha = day_reel_gate.render_sha256(_rows(conn)[0])
    conn.close()
    assert _day_cli(tmp_path, "--sha256", sha, "--evidence", DAY_APPROVE) == 0
    assert f"DAY_REEL approved {PROJECT}: {sha}" in capsys.readouterr().out
    conn = _conn(tmp_path)
    try:
        decision = conn.execute("SELECT * FROM day_reel_approvals").fetchone()
        assert (decision["state"], decision["media_sha256"]) == ("approved", sha)
        assert decision["evidence"] == DAY_APPROVE
        assert day_reel_gate.decision_source(conn, PROJECT) == "day_page"
        assert day_reel_gate.owner_problem(conn, PROJECT) is None
    finally:
        conn.close()
    # The bridge passes the same Approve again next cycle: nothing changes, nothing refused.
    assert _day_cli(tmp_path, "--sha256", sha, "--evidence", DAY_APPROVE) == 0
    assert "already_approved" in capsys.readouterr().out


def test_the_days_approve_never_covers_a_render_the_page_did_not_show(tmp_path, capsys):
    _run(tmp_path, FakeDrive({"day10.json": _request()}), photo_post_live=lambda link: None)
    assert _day_cli(tmp_path, "--sha256", "e" * 64, "--evidence", DAY_APPROVE) == 2
    assert "not_shown" in capsys.readouterr().out
    conn = _conn(tmp_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM day_reel_approvals").fetchone()[0] == 0
        assert day_reel_gate.owner_problem(conn, PROJECT)[0] == "not_approved"
        [alert] = _alerts(conn, RENDERED_AT, kinds=[queue_time.RERENDERED])
        assert "not the one queued" in alert["reason"]
        assert [a["id"] for a in queue_time.to_push(conn)] == [alert["id"]]
    finally:
        conn.close()


def test_the_days_approve_covers_only_that_days_reel(tmp_path, capsys):
    _run(tmp_path, FakeDrive({"day10.json": _request()}), photo_post_live=lambda link: None)
    conn = _conn(tmp_path)
    sha = day_reel_gate.render_sha256(_rows(conn)[0])
    conn.close()
    day_1 = DAY_APPROVE.replace("ireland-2026-11-10:", "ireland-2026-11-1:")
    assert _day_cli(tmp_path, "--sha256", sha, "--evidence", day_1) == 0
    assert "no reel of that day is waiting" in capsys.readouterr().out
    conn = _conn(tmp_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM day_reel_approvals").fetchone()[0] == 0
    finally:
        conn.close()


@pytest.mark.parametrize(
    "evidence",
    [
        "I approve",
        DAY_APPROVE.replace("signed day approve", "signed approve"),
        DAY_APPROVE.replace("c" * 64, "c" * 63),
    ],
)
def test_the_day_approval_needs_the_days_verified_evidence(tmp_path, capsys, evidence):
    _run(tmp_path, FakeDrive({"day10.json": _request()}), photo_post_live=lambda link: None)
    conn = _conn(tmp_path)
    sha = day_reel_gate.render_sha256(_rows(conn)[0])
    conn.close()
    assert _day_cli(tmp_path, "--sha256", sha, "--evidence", evidence) == 2
    assert "--from-day-approval needs the day's evidence" in capsys.readouterr().out


def test_a_drive_requests_own_time_still_floors_a_slot_booked_later(tmp_path):
    drive = FakeDrive({"day10.json": _request(at="2026-11-27T07:00:00+00:00")})
    _run(tmp_path, drive, photo_post_live=lambda link: None)
    conn = _conn(tmp_path)
    try:
        find = day_reel_schedule.booking_slot_finder(
            photo_live=lambda link: PHOTO_LIVE, cadence=lambda: CADENCE
        )
        queue_time.book_day_reels(conn, "2026-11-26T09:15:00+00:00", find)
        assert {r["scheduled_at"] for r in _rows(conn)} == {"2026-11-27T08:00:00+00:00"}
    finally:
        conn.close()


# --- 2. the photo post's time from Meta -----------------------------------------------


class _Page:
    """``FacebookReelsAdapter.list_recent_posts`` answers, for the Meta reader."""

    def __init__(self, posts=None, error=None):
        self.posts, self.error, self.calls = posts or [], error, 0

    def install(self, monkeypatch):
        from gomoveshift.publishing import facebook_adapter, meta_auth

        page = self

        def list_recent_posts(adapter, limit=50):
            page.calls += 1
            if page.error:
                raise page.error
            return page.posts

        monkeypatch.setattr(
            meta_auth,
            "load_meta_credentials",
            lambda d: {"page_id": "42", "page_access_token": "t"},
        )
        monkeypatch.setattr(facebook_adapter.FacebookReelsAdapter, "list_recent_posts",
                            list_recent_posts)  # fmt: skip
        return self


def _post(created, comment=None, by="42", message="Day 10 on Sheep's Head."):
    comments = {"data": [{"message": comment, "from": {"id": by}}]} if comment else {}
    return {"id": "42_1", "message": message, "created_time": created, "comments": comments}


def _lookup():
    from gomoveshift.publishing.day_reel_live import build_photo_post_lookup

    return build_photo_post_lookup(lambda: "/creds")


def test_the_photo_post_time_is_read_from_the_pages_own_first_comment_link(monkeypatch):
    _Page(
        [
            _post("2026-11-26T11:00:00+0000", f"Day 1 in full: {DAY_10[:-1]}"),  # #day-1
            _post("2026-11-26T10:00:00+0000", f"Day 10 in full: {DAY_10}", by="999"),  # not ours
            _post("2026-11-26T09:10:00+0000", f"Day 10 in full: {DAY_10}"),
            _post("2026-11-25T09:00:00+0000", message="An older post"),
        ]
    ).install(monkeypatch)
    assert _lookup()(DAY_10) == PHOTO_LIVE
    assert _lookup()(DAY_10.replace("day-10", "day-11")) is None


def test_a_failed_meta_read_is_unknown_never_not_live(monkeypatch):
    _Page(error=RuntimeError("(#190) token expired")).install(monkeypatch)
    with pytest.raises(day_reel_schedule.PhotoPostUnknownError, match="from Meta.*token expired"):
        day_reel_schedule.meta_photo_post_time(_lookup(), DAY_10)


def test_with_no_spool_row_the_reel_is_booked_on_metas_time_before_the_owner_stated_one(
    tmp_path, monkeypatch
):
    page = _Page([_post("2026-11-25T18:30:00+0000", f"Day 10 in full: {DAY_10}")])
    page.install(monkeypatch)
    drive = FakeDrive({"day10.json": _request(photo_post_at="2026-11-25T06:00:00+00:00")})
    outcomes, _ = _run(
        tmp_path, drive, photo_post_live=lambda link: None, meta_photo_post=_lookup()
    )
    assert outcomes[0].state == "enqueued", outcomes[0].reason
    assert "read from Meta" in outcomes[0].reason and "owner-stated" not in outcomes[0].reason
    conn = _conn(tmp_path)
    try:
        assert {r["scheduled_at"] for r in _rows(conn)} == {"2026-11-26T08:00:00+00:00"}
        assert day_reel_gate.slot_basis(conn, PROJECT)["basis"] == "meta"
    finally:
        conn.close()


def test_a_failed_meta_read_holds_the_slot_with_a_loud_alert_never_the_stated_time(
    tmp_path, monkeypatch
):
    _Page(error=RuntimeError("(#190) token expired")).install(monkeypatch)
    drive = FakeDrive({"day10.json": _request(photo_post_at="2026-11-25T06:00:00+00:00")})
    outcomes, _ = _run(
        tmp_path, drive, photo_post_live=lambda link: None, meta_photo_post=_lookup()
    )
    assert outcomes[0].state == "enqueued" and "its slot waits" in outcomes[0].reason
    conn = _conn(tmp_path)
    try:
        assert day_reel_gate.awaiting_photo_post(conn, PROJECT)
        [alert] = _alerts(conn, RENDERED_AT, kinds=[queue_time.PHOTO_POST_UNKNOWN])
        assert "token expired" in alert["reason"] and alert["cause"] == "photo_post"
        assert [a["id"] for a in queue_time.to_push(conn)] == [alert["id"]]  # pushed at once
        # The next pass reads Meta again: still failing, still one alert; once it reads,
        # the reel is booked and the alert goes.
        find = day_reel_schedule.booking_slot_finder(
            photo_live=lambda link: None, meta_live=_lookup(), cadence=lambda: CADENCE
        )
        assert queue_time.book_day_reels(conn, "2026-11-26T00:05:00+00:00", find) == []
        _Page([_post("2026-11-26T09:10:00+0000", f"Day 10 in full: {DAY_10}")]).install(monkeypatch)
        [line] = queue_time.book_day_reels(conn, "2026-11-26T09:15:00+00:00", find)
        assert "read from Meta" in line
        assert _alerts(conn, RENDERED_AT, kinds=[queue_time.PHOTO_POST_UNKNOWN]) == []
        assert {r["scheduled_at"] for r in _rows(conn)} == {BOOKED}
    finally:
        conn.close()


def _paused_for_token(conn):
    from gomoveshift.publishing.queue import AUTH_BLOCKED_PAUSE_REASON

    row = conn.execute("SELECT reason FROM platform_pauses WHERE platform='facebook'").fetchone()
    return bool(row) and (row[0] or "").startswith(AUTH_BLOCKED_PAUSE_REASON)


def test_a_refused_meta_token_at_render_pauses_facebook_and_the_alert_says_so(
    tmp_path, monkeypatch
):
    from gomoveshift.publishing.facebook_adapter import FacebookAuthBlockedError

    _Page(error=FacebookAuthBlockedError("(#190) token expired")).install(monkeypatch)
    drive = FakeDrive({"day10.json": _request()})
    _run(tmp_path, drive, photo_post_live=lambda link: None, meta_photo_post=_lookup())
    conn = _conn(tmp_path)
    try:
        assert _paused_for_token(conn)
        [alert] = _alerts(conn, RENDERED_AT, kinds=[queue_time.PHOTO_POST_UNKNOWN])
        assert alert["cause"] == "auth_blocked" and "Facebook is paused" in alert["reason"]
    finally:
        conn.close()


def test_a_refused_meta_token_while_booking_pauses_facebook_and_the_alert_says_so(
    tmp_path, monkeypatch
):
    from gomoveshift.publishing.facebook_adapter import FacebookAuthBlockedError

    _run(tmp_path, FakeDrive({"day10.json": _request()}), photo_post_live=lambda link: None)
    _Page(error=FacebookAuthBlockedError("(#190) token expired")).install(monkeypatch)
    conn = _conn(tmp_path)
    try:
        find = day_reel_schedule.booking_slot_finder(
            photo_live=lambda link: None, meta_live=_lookup(), cadence=lambda: CADENCE
        )
        [line] = queue_time.book_day_reels(conn, "2026-11-26T00:05:00+00:00", find)
        assert "Facebook is paused" in line and _paused_for_token(conn)
        assert day_reel_gate.awaiting_photo_post(conn, PROJECT)
    finally:
        conn.close()


def test_a_refused_token_reading_whether_the_day_is_public_is_never_called_not_public(
    tmp_path,
):
    from gomoveshift.publishing import enqueue_from_plan
    from gomoveshift.publishing.facebook_adapter import FacebookAuthBlockedError

    world = World(tmp_path)
    sidecar = world.rows()[0]["sidecar_path"]
    world.conn.close()
    import json

    records = json.loads(Path(sidecar).read_text())["shorts"]

    def refused(link):
        raise FacebookAuthBlockedError("(#190) token expired")

    with pytest.raises(FacebookAuthBlockedError):
        enqueue_from_plan._day_not_public(Path(sidecar), records, refused)


# --- 4. drain order -----------------------------------------------------------------


def test_a_due_day_reel_takes_its_platforms_turn_before_an_older_backlog_short(tmp_path):
    world = World(tmp_path)
    try:
        world.approve()
        # A backlog Short on Facebook, overdue since the day before: oldest slot of all.
        enqueue(world.conn, "drive-backlog", 3, "facebook", "b" * 64,
                scheduled_at="2026-11-25T08:00:00+00:00")  # fmt: skip
        world.conn.commit()
        sent = []
        result = drain_queue(
            world.conn,
            {
                p: (lambda row: sent.append((row["platform"], row["project_name"])))
                for p in day_reel_gate.PLATFORMS
            },  # fmt: skip
            now="2026-11-26T08:00:30+00:00",
            reel_live_lookup=lambda platform, row, record: None,
            reel_day_public=lambda link: True,
            reel_slot_for=Strict("late slot finder"),
        )
        assert ("facebook", PROJECT) in sent and ("facebook", "drive-backlog") not in sent
        assert result.succeeded == 3, result.errors
        backlog = world.conn.execute(
            "SELECT status FROM deliveries WHERE project_name='drive-backlog'"
        ).fetchone()
        assert backlog[0] == "queued"  # its turn is the next pass: one per platform per pass
    finally:
        world.conn.close()


def test_youtubes_one_short_an_hour_never_splits_a_day_reel(tmp_path):
    """A Short already out in the reel's hour once moved the reel's YouTube row alone, so
    Facebook and Instagram posted without it. The reel keeps its slot on all three."""
    from gomoveshift.publishing.queue import transition

    world = World(tmp_path)
    try:
        world.approve()
        other = enqueue(world.conn, "drive-backlog", 3, "youtube", "b" * 64,
                        scheduled_at="2026-11-26T08:20:00+00:00")  # fmt: skip
        transition(
            world.conn, other, "queued", "published", platform_upload_id="v1",
            published_at_source="platform_scheduled",
            platform_published_at="2026-11-26T08:20:00+00:00",
        )  # fmt: skip
        sent = []
        result = drain_queue(
            world.conn,
            {p: (lambda row: sent.append(row["platform"])) for p in day_reel_gate.PLATFORMS},
            now="2026-11-26T08:00:30+00:00",
            reel_live_lookup=lambda platform, row, record: None,
            reel_day_public=lambda link: True,
            reel_slot_for=Strict("late slot finder"),
        )
        assert sorted(sent) == sorted(day_reel_gate.PLATFORMS), result.errors
        assert result.moved_same_hour == 0
        assert {r["scheduled_at"] for r in world.rows() if r["project_name"] == PROJECT} == {
            "2026-11-26T08:00:00+00:00"
        }
    finally:
        world.conn.close()


# --- 5. a re-render after the approval ----------------------------------------------


def _rerender(tmp_path, drive, output=b"blurred reel, encoded again"):
    """Run the same request again (its ledger cleared): a re-render."""
    for ledger in (tmp_path / "state" / "requests").glob("*.json"):
        ledger.unlink()

    def render(source, out, mask, title=""):
        out.write_bytes(output)
        return {"masked_frames": 12}

    return _run(tmp_path, drive, renderer=render)[0]


def test_a_re_encode_after_the_approval_carries_it_over_with_both_shas(tmp_path):
    world = World(tmp_path)
    try:
        world.approve()
        old = world.sha
    finally:
        world.conn.close()
    [outcome] = _rerender(tmp_path, FakeDrive({"day10.json": _request()}))
    conn = _conn(tmp_path)
    try:
        new = day_reel_gate.render_sha256(_rows(conn)[0])
        assert new != old and outcome.state == "rerendered"
        assert "carries over" in outcome.reason and old in outcome.reason and new in outcome.reason
        decision = conn.execute("SELECT * FROM day_reel_approvals").fetchone()
        assert decision["media_sha256"] == new and decision["evidence"] == DAY_PAGE
        carry = conn.execute("SELECT * FROM day_reel_approval_carries").fetchone()
        assert (carry["from_sha256"], carry["to_sha256"]) == (old, new)
        [alert] = _alerts(conn, RENDERED_AT, kinds=[queue_time.RERENDERED])
        assert alert["cause"] == "approval_carried"
        assert day_reel_gate.owner_problem(conn, PROJECT) is None  # never held at the slot
    finally:
        conn.close()


def test_a_content_change_after_the_approval_is_said_at_render_time_and_asks_again(tmp_path):
    world = World(tmp_path)
    try:
        world.approve()
    finally:
        world.conn.close()
    drive = FakeDrive({"day10.json": _request(caption="A new caption for Day 10. #Ireland")})
    [outcome] = _rerender(tmp_path, drive)
    conn = _conn(tmp_path)
    try:
        assert outcome.state == "rerendered" and "approve the new render" in outcome.reason
        [alert] = _alerts(conn, RENDERED_AT, kinds=[queue_time.RERENDERED])
        assert alert["cause"] == "approval"
        assert [a["id"] for a in queue_time.to_push(conn)] == [alert["id"]]
        code, _ = day_reel_gate.owner_problem(conn, PROJECT)
        assert code == "rerendered"
    finally:
        conn.close()


# --- 6. a day not public, said when the reel is queued by hand -----------------------


def test_a_hand_queue_of_an_approved_reel_whose_day_is_a_draft_alerts_at_once(
    tmp_path, monkeypatch
):
    from tests.test_queue_time import CHAT, _queue_cli

    world = World(tmp_path / "render")
    sidecar = world.rows()[0]["sidecar_path"]
    world.conn.close()
    monkeypatch.setattr(day_reels, "journal_day_public", lambda link, timeout_s=20.0: False)
    assert _queue_cli(tmp_path / "queue", "add", sidecar, "--approved-in-chat", CHAT,
                      "--apply") == 0  # fmt: skip
    conn = _conn(tmp_path)
    try:
        [alert] = _alerts(conn, RENDERED_AT, kinds=[queue_time.DAY_NOT_PUBLIC])
        assert alert["approval_source"] == "chat" and DAY_10 in alert["reason"]
        assert [a["id"] for a in queue_time.to_push(conn)] == [alert["id"]]
    finally:
        conn.close()


# --- the feed ------------------------------------------------------------------------


def test_queue_alerts_json_offers_every_kind():
    from gomoveshift.cli.parser import _build_parser

    for kind in queue_time.ALERT_KINDS:
        args = _build_parser().parse_args(["queue", "alerts", "--json", "--kind", kind])
        assert args.kind == [kind]


# --- a missing notify URL is never silent ---------------------------------------------


@pytest.fixture
def no_push(monkeypatch):
    from gomoveshift.console import notify

    monkeypatch.setattr(notify, "_resolve_destination", lambda: ("", None))


def test_doctor_fails_when_no_alert_can_reach_the_phone(no_push):
    from gomoveshift.cli.handlers.doctor import FAIL, check_notify_destination

    result = check_notify_destination()
    assert result.status == FAIL and "none reaches the phone" in result.detail


def test_doctor_passes_with_a_push_destination(monkeypatch):
    from gomoveshift.cli.handlers.doctor import OK, check_notify_destination
    from gomoveshift.console import notify

    monkeypatch.setattr(notify, "_resolve_destination", lambda: ("https://ntfy.sh/a-topic", "env"))
    assert check_notify_destination().status == OK


def test_queue_alerts_and_day_reels_pending_say_when_alerts_are_not_pushed(
    tmp_path, capsys, no_push
):
    import json

    from gomoveshift.cli.handlers import queue_time as handler
    from tests.test_day_reel_e2e import _cli

    _run(tmp_path, FakeDrive({"day10.json": _request()}), photo_post_live=lambda link: None)
    config = type("C", (), {"seo": type("S", (), {"storage_path": str(tmp_path / "queue")})})
    args = type("A", (), {"json": True, "kind": None})
    assert handler.cmd_queue_alerts(args, config) == 0
    push = json.loads(capsys.readouterr().out)["push"]
    assert push["configured"] is False and "none reaches the phone" in push["problem"]
    assert _cli(None, tmp_path, "pending", "--json") == 0
    assert json.loads(capsys.readouterr().out)["push"] == push
    args.json = False
    handler.cmd_queue_alerts(args, config)
    assert "QUEUE_ALERTS_NOT_PUSHED no phone push destination" in capsys.readouterr().out


def test_a_dispatch_pass_with_alerts_it_cannot_push_says_so_on_its_error_lines(tmp_path, no_push):
    from gomoveshift.cli.handlers.dispatch_queue import record_and_push_missed_slots

    _run(tmp_path, FakeDrive({"day10.json": _request()}), photo_post_live=lambda link: None)
    conn = _conn(tmp_path)
    try:
        queue_time.record_alert(
            conn, queue_time.PHOTO_POST_WAITING, PROJECT, "waiting", cause="photo_post",
            now=RENDERED_AT,
        )  # fmt: skip
        errors = []
        assert (
            record_and_push_missed_slots(conn, [], errors, data_dir=tmp_path, now=RENDERED_AT) == 0
        )
        assert errors == [
            "notify: 1 alert(s) not pushed: "
            + __import__("gomoveshift.console.notify", fromlist=["x"]).destination_problem()
        ]
    finally:
        conn.close()


# --- exactly one push per cause ---------------------------------------------------------


@pytest.fixture
def pushes(monkeypatch):
    """Every phone push, by event and project, with no destination in sight."""
    from gomoveshift.console import notify

    sent = []
    monkeypatch.setattr(
        notify,
        "notify",
        lambda event, identity, status: (
            sent.append(
                (event, identity.get("project") or identity.get("_row", {}).get("project_name"))
            )
            or True
        ),
    )
    return sent


def test_a_reel_held_at_its_slot_is_pushed_once_not_as_a_hold_and_an_alert(tmp_path, pushes):
    from gomoveshift.cli.handlers.dispatch_queue import (
        push_day_reel_holds,
        record_and_push_missed_slots,
    )

    world = World(tmp_path)  # never approved: held at its slot
    try:
        late = queue_time.before_drain(world.conn, "2026-11-26T08:00:30+00:00")
        result = drain_queue(
            world.conn,
            {p: Strict(f"{p} upload") for p in day_reel_gate.PLATFORMS},
            now="2026-11-26T08:00:30+00:00",
            reel_live_lookup=lambda platform, row, record: None,
            reel_day_public=lambda link: True,
            reel_slot_for=Strict("late slot finder"),
        )
        assert result.held_day_reel == 3
        errors = list(result.errors)
        record_and_push_missed_slots(
            world.conn, late, errors, data_dir=tmp_path, now="2026-11-26T08:00:30+00:00"
        )
        push_day_reel_holds(world.conn, data_dir=tmp_path)
        assert pushes == [("queue_slot_missed", PROJECT)]
        # The next pass: still held for the same cause, nothing new to say.
        record_and_push_missed_slots(
            world.conn, [], [], data_dir=tmp_path, now="2026-11-26T09:05:00+00:00"
        )
        push_day_reel_holds(world.conn, data_dir=tmp_path)
        assert pushes == [("queue_slot_missed", PROJECT)]
    finally:
        world.conn.close()


def _item_two_hours_late(tmp_path):
    from datetime import timedelta

    conn = open_queue_db(tmp_path)
    slot = (datetime.now(UTC) - timedelta(hours=2)).replace(microsecond=0)
    for platform in ("facebook", "instagram"):
        enqueue(conn, "drive-x", 1, platform, "h1", scheduled_at=slot.isoformat())
    return conn, slot


def _console(tmp_path):
    from types import SimpleNamespace

    from gomoveshift.console import notify

    notify.check_missed_slots(
        data_dir=tmp_path / "console",
        config=SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path))),
    )


def test_a_stopped_drain_is_pushed_once_per_item_and_never_again_by_the_drain(tmp_path, pushes):
    conn, slot = _item_two_hours_late(tmp_path)  # no drain pass since the slot
    try:
        _console(tmp_path)
        assert pushes == [("slot_missed", "drive-x")]  # one item, not one per platform
        _console(tmp_path)
        # The drain runs again: the same missed slot is on record, so it is not pushed again.
        now = datetime.now(UTC).isoformat()
        queue_time.before_drain(conn, now)
        queue_time.after_drain(conn, now, before=[], errors=[])
        assert queue_time.push_alerts(conn, lambda alert: pushes.append(alert) or True) == 0
        assert pushes == [("slot_missed", "drive-x")]
    finally:
        conn.close()


def test_while_the_drain_runs_its_pass_alone_pushes_a_missed_slot(tmp_path, pushes):
    from datetime import timedelta

    conn, slot = _item_two_hours_late(tmp_path)
    try:
        for minutes in (100, 40):  # the drain ran since the slot and is still running
            queue_time.record_pass(
                conn, (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()
            )
        _console(tmp_path)
        assert pushes == []
        now = datetime.now(UTC).isoformat()
        queue_time.after_drain(conn, now, before=[], errors=[])
        assert len(queue_time.to_push(conn)) == 1
    finally:
        conn.close()


# --- the drain's real cadence, never an assumed hour --------------------------------------


def _passes_every(conn, minutes, count, last):
    from datetime import timedelta

    end = datetime.fromisoformat(last)
    for i in range(count):
        queue_time.record_pass(conn, (end - timedelta(minutes=minutes * i)).isoformat())


def test_with_a_15_minute_drain_a_slot_with_no_pass_for_25_minutes_is_late(tmp_path):
    conn = open_queue_db(tmp_path)
    try:
        _passes_every(conn, 15, 4, "2026-11-26T07:55:00+00:00")
        assert queue_time.drain_period(conn).total_seconds() == 15 * 60
        assert queue_time.is_late(conn, "2026-11-26T08:00:00+00:00", "2026-11-26T08:25:00+00:00")
    finally:
        conn.close()


def test_with_a_two_hourly_drain_a_slot_90_minutes_old_is_not_missed_yet(tmp_path):
    conn = open_queue_db(tmp_path)
    try:
        _passes_every(conn, 120, 4, "2026-11-26T07:55:00+00:00")
        assert queue_time.drain_period(conn).total_seconds() == 120 * 60
        assert not queue_time.is_late(
            conn, "2026-11-26T08:00:00+00:00", "2026-11-26T09:30:00+00:00"
        )
        assert queue_time.is_late(conn, "2026-11-26T08:00:00+00:00", "2026-11-26T10:06:00+00:00")
    finally:
        conn.close()


def test_a_drain_that_stopped_for_a_day_is_not_read_as_its_cadence(tmp_path):
    conn = open_queue_db(tmp_path)
    try:
        _passes_every(conn, 60, 3, "2026-11-25T07:05:00+00:00")
        queue_time.record_pass(conn, "2026-11-26T07:05:00+00:00")  # back after a day
        assert queue_time.drain_period(conn).total_seconds() == 3600
    finally:
        conn.close()
