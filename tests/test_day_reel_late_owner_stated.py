"""A reel approved after its slot, whose photo post went out from a browser (#790).

``day_reel_gate.reslot_late`` moves such a reel through ``late_slot_finder``, which
read only the media bridge spool: a browser-posted photo post has no row there, so the
reel held with "no published photo post links" even though it was booked on the
owner's stated time. The late path now uses the request's ``photo_post_at`` by the main
gate's rules (spool row wins; bad, future or unreadable-spool holds), and with none,
the reel's own booking when that booking came from a real photo-post time.
"""

from __future__ import annotations

from datetime import datetime, time, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from gomoveshift.publishing import day_reel_gate, day_reel_schedule
from gomoveshift.publishing.queue import open_queue_db
from tests.test_day_reels import DAY_10, NEXT_SLOT, PHOTO_LIVE, FakeDrive, _request, _run
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)

PROJECT = "day-reel-1-XmsePdmWUzVZ5EVTXZbzet"
UTC = timezone.utc
#: Shorts at 08:00, 12:00 and 18:00 in St. John's (UTC-3:30 in November).
NL_CADENCE = SimpleNamespace(
    regions={"nl": SimpleNamespace(shorts_times=(time(8), time(12), time(18)))},
    tz=ZoneInfo("America/St_Johns"),
)
AFTER_SLOT = "2026-11-26T09:00:00+00:00"  # an hour past the 08:00Z slot
NEW = "2026-11-26T11:30:00+00:00"  # 08:00 in St. John's: the next brand slot
LATER = "2026-11-26T15:30:00+00:00"  # 12:00 in St. John's
STATED = "2026-11-25T18:30:00+00:00"  # the owner's word: same as PHOTO_LIVE


def _world(tmp_path, *, stated=STATED, spool=None):
    """One day reel queued on the owner's stated time (spool empty), or on the spool's."""
    over = {"photo_post_at": stated} if stated is not None else {}
    outcomes, _ = _run(
        tmp_path, FakeDrive({"day10.json": _request(**over)}), photo_post_live=lambda link: spool
    )
    assert [o.state for o in outcomes] == ["enqueued"], outcomes[0].reason
    conn = open_queue_db(tmp_path / "queue")
    rows = [dict(r) for r in conn.execute("SELECT * FROM deliveries")]
    assert {r["scheduled_at"] for r in rows} == {NEXT_SLOT}
    return conn, day_reel_gate.render_sha256(rows[0])


def _finder(spool):
    return day_reel_schedule.late_slot_finder(photo_live=spool, cadence=lambda: NL_CADENCE)


#: The day page's signed approval (#793: ``approve`` takes nothing else from the page).
RECEIPT = (
    "day page day-3: signed approve at 1764000000 by owner@example.com (entry sha256 "
    + "a" * 64
    + ")"
)


def _approve_late(conn, sha, finder):
    return day_reel_gate.approve(
        conn, PROJECT, media_sha256=sha, evidence=RECEIPT,
        now=AFTER_SLOT, slot_for=finder,
    )  # fmt: skip


def _slots(conn):
    return {r[0] for r in conn.execute("SELECT scheduled_at FROM deliveries")}


def test_late_approval_with_an_empty_spool_moves_on_the_owner_stated_time(tmp_path):
    conn, sha = _world(tmp_path)
    moved = _approve_late(conn, sha, _finder(lambda link: None))
    assert moved is not None and moved[0] == NEW
    assert "owner-stated" in moved[1]
    assert _slots(conn) == {NEW}
    assert "owner-stated" in day_reel_gate.pending(conn)[0]["hold"]


def test_late_approval_with_a_spool_row_ignores_the_owner_stated_time(tmp_path):
    conn, sha = _world(tmp_path)
    spool = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)  # the spool says 10:00Z: from 13:00Z
    moved = _approve_late(conn, sha, _finder(lambda link: spool))
    assert moved == (LATER, "Thu 26 Nov 2026 12:00 NST")
    assert "owner-stated" not in moved[1]


def test_late_approval_with_an_unreadable_spool_holds_whatever_the_owner_said(tmp_path):
    conn, sha = _world(tmp_path)

    def unreadable(link):
        raise day_reel_schedule.PhotoPostUnknownError("GMS_PHOTO_POST_QUEUE_DB is not set")

    with pytest.raises(day_reel_schedule.PhotoPostUnknownError, match="not set"):
        _approve_late(conn, sha, _finder(unreadable))
    assert _slots(conn) == {NEXT_SLOT}


def test_late_approval_without_a_stated_time_uses_a_booking_made_on_the_spool(tmp_path):
    # Booked on the spool's real time; the row is gone by the late approval.
    conn, sha = _world(tmp_path, stated=None, spool=PHOTO_LIVE)
    moved = _approve_late(conn, sha, _finder(lambda link: None))
    assert moved is not None and moved[0] == NEW
    assert "owner-stated" not in moved[1] and "booked" in moved[1]


def test_late_approval_without_a_stated_time_or_a_real_booking_holds(tmp_path):
    conn, sha = _world(tmp_path, stated=None, spool=PHOTO_LIVE)
    # A reel queued before its booking was recorded: nothing says where its slot came from.
    conn.execute("DELETE FROM day_reel_slot_basis")
    conn.commit()
    with pytest.raises(day_reel_schedule.PhotoPostUnknownError, match="no published photo post"):
        _approve_late(conn, sha, _finder(lambda link: None))
    assert _slots(conn) == {NEXT_SLOT}


@pytest.mark.parametrize(
    "stated, needle",
    [
        ("2026-11-25T18:30:00", "UTC offset"),
        ("this evening", "not an ISO-8601"),
        ("2026-11-27T10:00:00+00:00", "in the future"),
    ],
)
def test_the_late_finder_holds_a_bad_or_future_stated_time(stated, needle):
    find = _finder(lambda link: None)
    basis = {"basis": "spool", "photo_live_at": STATED, "photo_post_at": stated}
    with pytest.raises(day_reel_schedule.PhotoPostUnknownError, match=needle):
        find(DAY_10, datetime.fromisoformat(AFTER_SLOT), set(), basis=basis)


def test_the_late_finder_never_reads_the_basis_when_the_spool_has_a_row():
    find = _finder(lambda link: PHOTO_LIVE)
    basis = {"basis": "owner_stated", "photo_live_at": STATED, "photo_post_at": "garbage"}
    slot, label = find(DAY_10, datetime.fromisoformat(AFTER_SLOT), set(), basis=basis)
    assert slot == NEW and "owner-stated" not in label
