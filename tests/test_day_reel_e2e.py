"""A day reel end to end, with fakes: render -> owner approval -> Facebook,
Instagram and YouTube exactly once -> the next cycle does nothing.

Mirrors the photo post's end-to-end test. Every fake fails the test on a call it
did not expect, so a guard that lets one more call out (an upload, a platform read,
a site read) shows up here as a failure, not as a silent double post.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from gomoveshift.operator_hold import global_hold_path
from gomoveshift.publishing import day_reel_gate, day_reel_schedule
from gomoveshift.publishing.dispatch import (
    MetaRateLimitedError,
    ThrottledDeliveryError,
    drain_queue,
)
from gomoveshift.publishing.queue import open_queue_db
from tests.test_day_reels import DAY_10, NEXT_SLOT, PHOTO_LIVE, FakeDrive, _request, _run
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)

RECEIPT = (
    "day page day-10-1: signed approve at 1764000000 by joe@example.com "
    "(entry sha256 " + "a" * 64 + ")"
)
PROJECT = "day-reel-1-XmsePdmWUzVZ5EVTXZbzet"
AT_SLOT = "2026-11-26T08:00:30+00:00"
#: The owner approves before the reel's 08:00 slot, so it posts at that slot.
BEFORE_SLOT = "2026-11-26T07:00:00+00:00"


class Strict:
    """A fake outbound call: answers from a script, fails on any call beyond it."""

    def __init__(self, name, *answers):
        self.name, self.answers, self.calls = name, list(answers), []

    def __call__(self, *args):
        self.calls.append(args)
        if not self.answers:
            pytest.fail(f"unexpected outbound call to {self.name}: {args!r}")
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class World:
    """One rendered day reel in a fresh queue, and the fakes around it."""

    def __init__(self, tmp_path):
        outcomes, _ = _run(tmp_path, FakeDrive({"day10.json": _request()}))
        assert [o.state for o in outcomes] == ["enqueued"], outcomes
        self.conn = open_queue_db(tmp_path / "queue")
        rows = self.rows()
        assert {r["platform"] for r in rows} == set(day_reel_gate.PLATFORMS)
        assert {r["project_name"] for r in rows} == {PROJECT}
        assert {r["scheduled_at"] for r in rows} == {NEXT_SLOT}
        self.sha = day_reel_gate.render_sha256(rows[0])

    def rows(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM deliveries ORDER BY id")]

    def status(self):
        return {r["platform"]: r["status"] for r in self.rows()}

    def approve(self, now=BEFORE_SLOT, slot_for=None):
        return day_reel_gate.approve(
            self.conn, PROJECT, media_sha256=self.sha,
            evidence=RECEIPT, now=now, slot_for=slot_for,
        )  # fmt: skip

    def drain(self, now=AT_SLOT, *, uploads=None, live=None, public=None, slot_for=None):
        """One cycle. ``uploads``: platform -> Strict; ``live``/``public``/``slot_for``:
        Strict (a slot finder is asked only for a reel approved after its slot)."""
        uploads = uploads or {}
        handlers = {p: uploads.get(p) or Strict(f"{p} upload") for p in day_reel_gate.PLATFORMS}
        live = live or Strict("already-live read")
        public = public or Strict("site read")
        slot_for = slot_for or Strict("late slot finder")
        result = drain_queue(
            self.conn,
            {p: (lambda row, h=h: h(row["platform"])) for p, h in handlers.items()},
            now=now,
            reel_live_lookup=lambda platform, row, record: live(platform),
            reel_day_public=lambda link: public(link),
            reel_slot_for=slot_for,
        )
        return result, handlers


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.conn.close()


def _all(answer):
    return [answer] * 3


def test_render_approve_post_to_all_three_once_then_nothing(world):
    # Before the owner's approval nothing goes out and nothing is read.
    result, handlers = world.drain()
    assert result.held_day_reel == 3 and result.attempted == 0
    assert all(h.calls == [] for h in handlers.values())
    assert (
        "waiting for your approval on the Approve page"
        in day_reel_gate.holds_to_push(world.conn)[0]["reason"]
    )

    world.approve()
    uploads = {p: Strict(f"{p} upload", None) for p in day_reel_gate.PLATFORMS}
    result, _ = world.drain(
        uploads=uploads, live=Strict("live", *_all(None)), public=Strict("site", *_all(True))
    )
    assert result.succeeded == 3, result.errors
    assert {p: len(u.calls) for p, u in uploads.items()} == dict.fromkeys(uploads, 1)
    assert set(world.status().values()) == {"published"}

    # The second cycle: every fake fails on any call.
    result, _ = world.drain(now="2026-11-27T08:00:00+00:00")
    assert result.attempted == 0 and result.held_day_reel == 0


@pytest.mark.parametrize("live_on", [("facebook", "instagram", "youtube"), ("facebook",)])
def test_a_reel_already_live_is_never_posted_twice_per_platform(world, live_on):
    world.approve()
    answers = {p: (f"https://example.com/{p}/live" if p in live_on else None) for p in
               ("facebook", "instagram", "youtube")}  # fmt: skip
    uploads = {p: Strict(f"{p} upload", *([] if p in live_on else [None])) for p in answers}
    live = Strict("live", *[answers[p] for p in sorted(answers, key=_drain_order(world))])
    result, _ = world.drain(uploads=uploads, live=live, public=Strict("site", *_all(True)))
    assert result.already_live == len(live_on), result.errors
    assert result.succeeded == 3 - len(live_on)
    for platform in answers:
        assert len(uploads[platform].calls) == (0 if platform in live_on else 1)
    assert set(world.status().values()) == {"published"}
    for row in world.rows():
        if row["platform"] in live_on:
            assert row["permalink"] == answers[row["platform"]]
    result, _ = world.drain(now="2026-11-27T08:00:00+00:00")
    assert result.attempted == 0 and result.already_live == 0


def _drain_order(world):
    order = [
        r["platform"] for r in sorted(world.rows(), key=lambda r: (r["scheduled_at"], r["id"]))
    ]
    return order.index


def test_a_recorded_mark_closes_that_platform_without_reading_it(world):
    world.approve()
    day_reel_gate.mark_already_live(
        world.conn, PROJECT, "facebook", "https://www.facebook.com/reel/1/",
        source="test", now=AT_SLOT,
    )  # fmt: skip
    uploads = {"instagram": Strict("ig", None), "youtube": Strict("yt", None)}
    result, handlers = world.drain(
        uploads=uploads, live=Strict("live", None, None), public=Strict("site", *_all(True))
    )
    assert result.already_live == 1 and result.succeeded == 2
    assert handlers["facebook"].calls == []


def test_a_live_check_that_cannot_read_holds_and_posts_nothing(world):
    world.approve()
    result, handlers = world.drain(
        live=Strict("live", *_all(RuntimeError("HTTP 500"))), public=Strict("site", *_all(True))
    )
    assert result.held_day_reel == 3 and result.attempted == 0
    assert all(h.calls == [] for h in handlers.values())
    assert "could not prove it is not already live" in result.errors[0]


def test_the_operator_hold_stops_the_reel_before_any_read(world):
    world.approve()
    global_hold_path().parent.mkdir(parents=True, exist_ok=True)
    global_hold_path().write_text("owner stop", encoding="utf-8")
    try:
        result, handlers = world.drain()
    finally:
        global_hold_path().unlink()
    assert result.held_operator == 3 and result.attempted == 0
    assert all(h.calls == [] for h in handlers.values())


def test_a_meta_rate_limit_waits_on_both_meta_platforms_without_a_charge(world):
    world.approve()
    order = sorted(world.rows(), key=lambda r: (r["scheduled_at"], r["id"]))
    first_meta = next(r["platform"] for r in order if r["platform"] != "youtube")
    other_meta = {"facebook": "instagram", "instagram": "facebook"}[first_meta]
    refused = MetaRateLimitedError("[graph http=403 code=4 subcode=-] Meta rate limit")
    uploads = {first_meta: Strict("meta", refused), "youtube": Strict("yt", None)}
    reads = 2  # the throttled Meta platform and YouTube; the other Meta platform waits
    result, handlers = world.drain(
        uploads=uploads, live=Strict("live", *([None] * reads)),
        public=Strict("site", *_all(True)),
    )  # fmt: skip
    assert result.throttled == 1 and handlers[other_meta].calls == []
    row = {r["platform"]: r for r in world.rows()}[first_meta]
    assert row["attempt_count"] == 1 and row["status"] == "queued"
    assert "http=403 code=4" in row["error_detail"]
    wait = datetime.fromisoformat(row["next_attempt_at"]) - datetime.fromisoformat(AT_SLOT)
    assert wait == timedelta(minutes=15)

    later = (datetime.fromisoformat(AT_SLOT) + timedelta(minutes=16)).isoformat()
    uploads = {"facebook": Strict("fb", None), "instagram": Strict("ig", None)}
    result, _ = world.drain(
        later, uploads=uploads, live=Strict("live", None, None), public=Strict("s", True, True)
    )
    assert result.succeeded == 2
    assert set(world.status().values()) == {"published"}


def test_a_youtube_quota_refusal_waits_without_a_charge(world):
    world.approve()
    uploads = {
        "facebook": Strict("fb", None),
        "instagram": Strict("ig", None),
        "youtube": Strict("yt", ThrottledDeliveryError("quotaExceeded")),
    }
    result, _ = world.drain(
        uploads=uploads, live=Strict("live", *_all(None)), public=Strict("site", *_all(True))
    )
    assert result.succeeded == 2 and result.throttled == 1
    row = {r["platform"]: r for r in world.rows()}["youtube"]
    assert row["status"] == "queued" and row["next_attempt_reason"] == "platform_throttle"
    # Inside its wait, nothing calls YouTube again.
    result, _ = world.drain("2026-11-26T09:00:00+00:00")
    assert result.attempted == 0


def test_a_day_not_public_holds_the_reel(world):
    world.approve()
    result, handlers = world.drain(public=Strict("site", *_all(False)))
    assert result.held_day_reel == 3 and result.attempted == 0
    assert all(h.calls == [] for h in handlers.values())
    assert DAY_10 in result.errors[0] and "not public yet" in result.errors[0]


def test_discard_cancels_all_three_and_nothing_ever_goes_out(world):
    assert day_reel_gate.discard(world.conn, PROJECT, evidence=RECEIPT, now=AT_SLOT)
    assert set(world.status().values()) == {"cancelled"}
    with pytest.raises(ValueError, match="discarded"):
        world.approve()
    result, _ = world.drain()
    assert result.attempted == 0 and result.held_day_reel == 0


def test_fewer_than_three_platforms_never_posts(world):
    world.approve()
    with world.conn:
        world.conn.execute("DELETE FROM deliveries WHERE platform='youtube'")
    result, handlers = world.drain()
    assert result.held_day_reel == 2 and result.attempted == 0
    assert "never fewer" in result.errors[0]
    assert all(h.calls == [] for h in handlers.values())


def test_an_approval_covers_only_the_render_it_saw(world):
    with pytest.raises(ValueError, match="not the one queued"):
        day_reel_gate.approve(
            world.conn, PROJECT, media_sha256="0" * 64, evidence=RECEIPT, now=AT_SLOT
        )
    with pytest.raises(ValueError, match="evidence"):
        day_reel_gate.approve(
            world.conn, PROJECT, media_sha256=world.sha, evidence=" ", now=AT_SLOT
        )
    result, _ = world.drain()
    assert result.attempted == 0 and result.held_day_reel == 3


def test_a_discard_after_any_platform_started_is_refused(world):
    world.approve()
    uploads = {p: Strict(p, None) for p in day_reel_gate.PLATFORMS}
    world.drain(uploads=uploads, live=Strict("l", *_all(None)), public=Strict("s", *_all(True)))
    with pytest.raises(ValueError, match="already started"):
        day_reel_gate.discard(world.conn, PROJECT, evidence="late", now=AT_SLOT)


def test_every_hold_is_pushed_once_per_reason(world, monkeypatch, tmp_path):
    from gomoveshift.cli.handlers import dispatch_queue
    from gomoveshift.console import notify

    pushed = []
    monkeypatch.setattr(
        notify, "notify", lambda event, identity, status: pushed.append(status) or True
    )
    world.drain()
    assert dispatch_queue.push_day_reel_holds(world.conn, tmp_path / "notify") == 1
    world.drain()  # the same reason again: no second push
    assert dispatch_queue.push_day_reel_holds(world.conn, tmp_path / "notify") == 0
    world.approve()
    world.drain(public=Strict("site", *_all(False)))  # a new reason: pushed once
    assert dispatch_queue.push_day_reel_holds(world.conn, tmp_path / "notify") == 1
    assert len(pushed) == 2 and "approval" in pushed[0] and "not public" in pushed[1]


def test_an_unwired_check_holds_every_day_reel(world):
    world.approve()
    result = drain_queue(world.conn, {p: Strict(p) for p in day_reel_gate.PLATFORMS}, now=AT_SLOT)
    assert result.held_day_reel == 3 and result.attempted == 0


# --- the box's commands -------------------------------------------------------------

EVIDENCE = (
    "day page ireland-2026-11-10: signed approve at 1764144000 by owner@example.com "
    "(entry sha256 " + "a" * 64 + ")"
)


def _cli(world, tmp_path, *argv):
    from types import SimpleNamespace

    from gomoveshift.cli.handlers import day_reels as handler
    from gomoveshift.cli.parser import _build_parser

    args = _build_parser().parse_args(["day-reels", *argv])
    config = SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path / "queue")))
    return handler.cmd_day_reels(args, config)


def test_pending_lists_the_reel_for_the_day_page(world, tmp_path, capsys):
    import json

    assert _cli(world, tmp_path, "pending", "--json") == 0
    [reel] = json.loads(capsys.readouterr().out)["reels"]
    assert reel["project"] == PROJECT and reel["state"] == "awaiting_approval"
    assert reel["media_sha256"] == world.sha and reel["journal_link"] == DAY_10
    assert set(reel["words"]) == set(day_reel_gate.PLATFORMS)
    assert reel["words"]["instagram"].endswith("link in our bio.")


def test_record_approval_needs_the_signed_page_entry(world, tmp_path, capsys, monkeypatch):
    assert _cli(world, tmp_path, "record-approval", "--project", PROJECT, "--sha256", world.sha,
                "--evidence", "I approve") == 2  # fmt: skip
    assert "signed entry" in capsys.readouterr().out
    # The box's clock is past the reel's slot: the approval moves it, never posts at once.
    # A real finder never returns a slot before now, so the fake gives one after the clock.
    later = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0).isoformat()
    monkeypatch.setattr(
        day_reel_schedule,
        "late_slot_finder",
        lambda: lambda link, now, taken, basis=None: (later, "the label"),
    )
    assert _cli(world, tmp_path, "record-approval", "--project", PROJECT, "--sha256", world.sha,
                "--evidence", EVIDENCE) == 0  # fmt: skip
    assert "moved to the label (approved after its slot)" in capsys.readouterr().out
    _post_all(world, later)


def test_discard_and_already_posted_from_the_box(world, tmp_path):
    assert _cli(world, tmp_path, "already-posted", "--project", PROJECT, "--platform",
                "instagram", "--url", "https://www.instagram.com/reel/abc/") == 0  # fmt: skip
    assert _cli(world, tmp_path, "discard", "--project", PROJECT) == 0
    assert set(world.status().values()) == {"cancelled"}
    assert _cli(world, tmp_path, "discard", "--project", PROJECT) == 0  # nothing left: no-op


def test_a_refused_token_on_the_live_read_pauses_the_platform_and_holds(world):
    from gomoveshift.publishing.facebook_adapter import FacebookAuthBlockedError

    world.approve()
    refused = FacebookAuthBlockedError("(#190) access token refused")
    result, handlers = world.drain(
        live=Strict("live", *_all(refused)), public=Strict("site", *_all(True))
    )
    assert result.held_day_reel == 3 and result.attempted == 0
    assert all(h.calls == [] for h in handlers.values())
    paused = {r[0] for r in world.conn.execute("SELECT platform FROM platform_pauses")}
    assert paused == set(day_reel_gate.PLATFORMS)
    assert "paused, access token refused" in result.errors[0]


def test_the_account_read_matches_the_reels_own_words_since_it_was_queued(
    world, monkeypatch, tmp_path
):
    from google.auth.exceptions import RefreshError

    from gomoveshift.pipeline.drive_phases import youtube_uploader
    from gomoveshift.publishing import day_reel_live, instagram_adapter, meta_auth
    from gomoveshift.publishing import youtube_uploads_listing as listing
    from gomoveshift.publishing.youtube_uploads_listing import Upload

    row = next(r for r in world.rows() if r["platform"] == "instagram")
    record = day_reel_gate._record(row)
    since = day_reel_gate.recent_since(row)
    words = day_reel_gate.caption_for(record, "instagram")
    old = (since - timedelta(days=1)).isoformat()
    new = (since + timedelta(days=1)).isoformat()
    media = [
        {"caption": words, "timestamp": old, "permalink": "https://ig.test/old"},
        {"caption": "another day entirely, nothing like it", "timestamp": new,
         "permalink": "https://ig.test/other"},
        {"caption": words, "timestamp": new, "permalink": "https://ig.test/this"},
    ]  # fmt: skip

    class Adapter:
        def __init__(self, meta):
            assert meta == {"test": True}

        def list_recent_media(self, limit):
            return media

    monkeypatch.setattr(meta_auth, "load_meta_credentials", lambda path: {"test": True})
    monkeypatch.setattr(instagram_adapter, "InstagramReelsAdapter", Adapter)
    lookup = day_reel_live.build_live_lookup(lambda: tmp_path)
    assert lookup("instagram", row, record) == "https://ig.test/this"
    media.pop()  # Only the old post and another reel's words are left: not live.
    assert day_reel_live.build_live_lookup(lambda: tmp_path)("instagram", row, record) is None

    yt_row = next(r for r in world.rows() if r["platform"] == "youtube")
    title = day_reel_gate.caption_for(record, "youtube")
    uploads = [Upload("abc", title, new, publish_at=None, privacy="public", duration_sec=30.0)]
    monkeypatch.setattr(youtube_uploader.YouTubeUploader, "_build_service", lambda self: "svc")
    monkeypatch.setattr(listing, "list_uploads", lambda service, limit=None: uploads)
    found = day_reel_live.build_live_lookup(lambda: tmp_path)("youtube", yt_row, record)
    assert found == "https://youtu.be/abc"

    def refused(service, limit=None):
        raise RefreshError("invalid_grant: token revoked")

    monkeypatch.setattr(listing, "list_uploads", refused)
    with pytest.raises(day_reel_live.LiveReadRefusedError) as raised:
        day_reel_live.build_live_lookup(lambda: tmp_path)("youtube", yt_row, record)
    assert raised.value.queue_state == "auth_blocked"


# --- a reel approved after its slot (gap 2) -------------------------------------

#: A brand calendar in a zone that is not UTC in November (St. John's is UTC-3:30), so
#: a slot read in the wrong zone shows: shorts at 08:00, 12:00 and 18:00 there.
NL_CADENCE = SimpleNamespace(
    regions={"nl": SimpleNamespace(shorts_times=(time(8), time(12), time(18)))},
    tz=ZoneInfo("America/St_Johns"),
)
AFTER_SLOT = "2026-11-26T09:00:00+00:00"  # 05:30 in St. John's, an hour past the 08:00Z slot
NEW = "2026-11-26T11:30:00+00:00"  # 08:00 in St. John's: the next brand slot
NEXT_FREE = "2026-11-26T15:30:00+00:00"  # 12:00 in St. John's


def _finder():
    return day_reel_schedule.late_slot_finder(
        photo_live=lambda link: PHOTO_LIVE, cadence=lambda: NL_CADENCE
    )


def _slots(world):
    return {r["scheduled_at"] for r in world.rows()}


def _post_all(world, now):
    uploads = {p: Strict(f"{p} upload", None) for p in day_reel_gate.PLATFORMS}
    result, _ = world.drain(
        now, uploads=uploads, live=Strict("live", *_all(None)), public=Strict("site", *_all(True))
    )
    assert result.succeeded == 3, result.errors
    assert {p: len(u.calls) for p, u in uploads.items()} == dict.fromkeys(uploads, 1)


def test_approved_before_its_slot_it_posts_at_that_slot(world):
    assert world.approve(BEFORE_SLOT, slot_for=Strict("late slot finder")) is None
    assert _slots(world) == {NEXT_SLOT}
    _post_all(world, AT_SLOT)


def test_approved_after_its_slot_it_moves_to_the_next_brand_slot_never_posts_at_once(world):
    moved = world.approve(AFTER_SLOT, slot_for=_finder())
    assert moved == (NEW, "Thu 26 Nov 2026 08:00 NST")
    assert _slots(world) == {NEW}
    assert "moved to Thu 26 Nov 2026 08:00 NST" in day_reel_gate.pending(world.conn)[0]["hold"]
    assert day_reel_gate.pending(world.conn)[0]["scheduled_at"] == NEW  # the day page's slot
    result, _ = world.drain(AFTER_SLOT)  # every fake fails on any call: nothing goes out
    assert result.attempted == 0
    _post_all(world, NEW)


def test_a_slot_another_reel_holds_is_skipped(world):
    world.conn.execute(
        "INSERT INTO deliveries (project_name, short_index, platform, plan_hash, status, "
        "scheduled_at, created_at, updated_at) VALUES ('day-reel-other', 1, 'youtube', 'x', "
        "'queued', ?, ?, ?)",
        (NEW, AFTER_SLOT, AFTER_SLOT),
    )
    world.conn.commit()
    assert world.approve(AFTER_SLOT, slot_for=_finder())[0] == NEXT_FREE
    assert {r["scheduled_at"] for r in world.rows() if r["project_name"] == PROJECT} == {NEXT_FREE}


def test_approved_late_without_a_move_it_moves_at_send_time(world):
    world.approve(AFTER_SLOT)  # recorded with no slot finder (an older box, or a failed read)
    result, handlers = world.drain(
        AFTER_SLOT, public=Strict("site", *_all(True)), slot_for=_finder()
    )
    assert result.reslotted_day_reel == 1 and result.attempted == 0
    assert all(h.calls == [] for h in handlers.values())
    assert "moved to Thu 26 Nov 2026 08:00 NST" in result.errors[0]
    assert _slots(world) == {NEW}
    _post_all(world, NEW)


def test_a_late_reel_whose_new_slot_cannot_be_found_holds(world):
    # A reel queued before its booking was recorded: with the spool showing no photo post,
    # nothing says when it went live (a recorded booking moves it instead: see
    # tests/test_day_reel_late_owner_stated.py).
    world.conn.execute("DELETE FROM day_reel_slot_basis")
    world.conn.commit()
    world.approve(AFTER_SLOT)
    unknown = day_reel_schedule.late_slot_finder(
        photo_live=lambda link: None, cadence=lambda: NL_CADENCE
    )
    result, handlers = world.drain(AFTER_SLOT, public=Strict("site", *_all(True)), slot_for=unknown)
    assert result.held_day_reel == 3 and result.attempted == 0
    assert "new slot can't be set: no published photo post links" in result.errors[0]
    assert _slots(world) == {NEXT_SLOT}
