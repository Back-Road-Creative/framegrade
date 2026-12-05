"""A day reel renders and queues before its day's photo post; only its slot waits.

``day-reels process`` queues a reel as soon as its inputs exist. While the day's photo
post is not live (or its time can't be read) the reel sits at a placeholder slot with
slot basis ``awaiting_photo_post``: the gate holds it, no missed-slot alarm. Each
``dispatch-queue`` pass books it (``queue_time.book_day_reels``) from the media bridge
spool, then the owner-stated ``photo_post_at``. A failed read is never "not live": a
``photo_post_unknown`` alert, pushed at once.
"""

from __future__ import annotations

from datetime import datetime, timezone

from gomoveshift.publishing import day_reel_gate, day_reel_schedule, queue_time
from gomoveshift.publishing.dispatch import drain_queue
from gomoveshift.publishing.queue import open_queue_db
from tests.test_day_reel_e2e import PROJECT, RECEIPT, Strict, _all
from tests.test_day_reels import CADENCE, DAY_10, FakeDrive, _request, _run
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)

UTC = timezone.utc
#: The reel is rendered at 23:00 UTC; the day's photo post is not live yet.
RENDERED_AT = "2026-11-25T23:00:00+00:00"
#: The photo post goes live the next morning, 09:10 UTC: the reel's slot is 12:10 or later.
PHOTO_LIVE = datetime(2026, 11, 26, 9, 10, tzinfo=UTC)
BOOKED = "2026-11-26T18:00:00+00:00"


def _conn(tmp_path):
    return open_queue_db(tmp_path / "queue")


def _rows(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM deliveries ORDER BY id")]


def _alerts(conn, now, kinds=None):
    return queue_time.alerts(conn, now=now, kinds=kinds, prune=False)


def test_the_reel_renders_and_queues_before_the_photo_post_and_only_its_slot_waits(tmp_path):
    # The reel renders before the day's photo post is live: nothing to come back for.
    drive = FakeDrive({"day10.json": _request()})
    outcomes, calls = _run(tmp_path, drive, photo_post_live=lambda link: None)
    assert [o.state for o in outcomes] == ["enqueued"], outcomes[0].reason
    assert calls and "its slot waits for the day's photo post" in outcomes[0].reason
    conn = _conn(tmp_path)
    try:
        rows = _rows(conn)
        sha = day_reel_gate.render_sha256(rows[0])
        # The owner approves it now: rendered already, nothing to come back for.
        day_reel_gate.approve(
            conn, PROJECT, media_sha256=sha, evidence=RECEIPT, now="2026-11-25T23:30:00+00:00"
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
