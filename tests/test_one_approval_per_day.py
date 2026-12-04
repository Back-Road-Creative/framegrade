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
