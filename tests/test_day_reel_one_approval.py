"""One approval per day, the photo post's time from Meta, and a re-render after approval.

* ``day-reels record-approval --from-day-approval``: the day's own signed Approve
  approves every reel of that day whose render the day page showed; a render it did not
  show is never approved (a ``rerendered_after_approval`` alert, pushed).
* With no spool row, the photo post's time is read from Meta (the Page's own published
  post linking the day). A failed read is never "not live"; a refused token also pauses
  Facebook.
* A re-render after the approval is said at render time: the same plan inputs (a
  re-encode, the source video's sha256 among them) carry the approval over with both
  shas; a content change asks again.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from gomoveshift.publishing import day_reel_gate, day_reel_schedule, queue_time
from gomoveshift.publishing.queue import open_queue_db
from tests.test_day_reel_e2e import PROJECT, RECEIPT, World
from tests.test_day_reels import CADENCE, DAY_10, FakeDrive, _request, _run
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)

UTC = timezone.utc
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


# --- the day's one Approve covers its reel ----------------------------------------------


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
        assert "the next Approve on the Approve page" in alert["reason"]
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


# --- the photo post's time from Meta -------------------------------------------------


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


# --- a re-render after the approval -------------------------------------------------


def _rerender(tmp_path, drive, output=b"blurred reel, encoded again"):
    """Run the same request again (its ledger cleared): a re-render."""
    for ledger in (tmp_path / "state" / "requests").glob("*.json"):
        ledger.unlink()

    def render(source, out, mask, title="", **_shown):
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
        assert decision["media_sha256"] == new and decision["evidence"] == RECEIPT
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


def _burning(place):
    """A renderer that reports the place label it actually burned (or none)."""

    def render(source, out, mask, title="", **asked):
        out.write_bytes(f"blurred reel burned with {place!r}".encode())
        return {"masked_frames": 12, "title_card": title, **({"place": place} if place else {})}

    return render


@pytest.mark.parametrize("refit", ["County Cork", ""])
def test_a_re_render_whose_fitted_place_changed_asks_for_approval_again(tmp_path, refit):
    """Same request, same place asked for; the render fits it differently (the place,
    then the county, then none): different text on screen, so the approval never carries."""
    drive = FakeDrive({"day10.json": _request(place="Dooneen, Sheep's Head")})
    [first], _ = _run(tmp_path, drive, renderer=_burning("Dooneen, Sheep's Head"))
    assert first.state == "enqueued", first
    conn = _conn(tmp_path)
    try:
        day_reel_gate.approve(
            conn, PROJECT, media_sha256=day_reel_gate.render_sha256(_rows(conn)[0]),
            evidence=RECEIPT, now="2026-11-26T07:00:00+00:00",
        )  # fmt: skip
    finally:
        conn.close()
    for ledger in (tmp_path / "state" / "requests").glob("*.json"):
        ledger.unlink()
    [outcome], _ = _run(tmp_path, drive, renderer=_burning(refit))
    conn = _conn(tmp_path)
    try:
        assert outcome.state == "rerendered" and "approve the new render" in outcome.reason
        assert conn.execute("SELECT * FROM day_reel_approval_carries").fetchone() is None
        code, _ = day_reel_gate.owner_problem(conn, PROJECT)
        assert code == "rerendered"
    finally:
        conn.close()


def test_the_digest_covers_the_burned_text_and_the_render_version(monkeypatch):
    from gomoveshift.publishing import day_reels

    req = type("R", (), {"caption": "c", "recording_date": "2026-11-25"})()
    base = dict(source_sha="s", shown={"place": "P"}, request=req, link="l", platforms=["x"])
    same = day_reels.render_inputs_sha256(**base, burned={"place": "P"})
    assert same == day_reels.render_inputs_sha256(**base, burned={"place": "P"})
    assert same != day_reels.render_inputs_sha256(**base, burned={"place": "County Cork"})
    assert same != day_reels.render_inputs_sha256(**base, burned={"place": None})
    monkeypatch.setattr(day_reels, "RENDER_VERSION", "day-reel-burn/next")
    assert same != day_reels.render_inputs_sha256(**base, burned={"place": "P"})
