"""A day reel never links to a journal day that is not public yet (2026-12-04).

``journal-day --apply`` now saves the day as a draft by default: the site keeps it off
the public page until the day's one Approve on the phone. The reel handed over with
``--reel-video`` carries the ``#day-N`` link, so ``day-reels`` must read the site the
way a visitor does. The reel is rendered and queued at once (so the day's one Approve
covers it too), the day not being public is alerted then, and the drain holds the reel
at its slot while that day is not public, or can't be read.
"""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from gomoveshift.publishing import day_reels
from tests.test_day_reel_e2e import RECEIPT
from tests.test_day_reels import DAY_10, FakeDrive, _request, _rows, _run
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)

#: The real site read, kept before the autouse conftest fixture swaps in "always public".
_REAL_DAY_PUBLIC = day_reels.journal_day_public


def _day_alerts(tmp_path):
    from gomoveshift.publishing import queue_time
    from gomoveshift.publishing.queue import open_queue_db

    conn = open_queue_db(tmp_path / "queue")
    try:
        return queue_time.alerts(conn, kinds=[queue_time.DAY_NOT_PUBLIC], prune=False)
    finally:
        conn.close()


def test_a_reel_whose_day_is_a_draft_is_queued_with_an_alert_and_held_at_its_slot(tmp_path):
    """Rendered and queued at once, so the day's one Approve covers the reel too; the
    day not being public is said now (an alert), and the drain's gate holds the reel at
    its slot until the day is public."""
    from gomoveshift.publishing import day_reel_gate
    from gomoveshift.publishing.queue import open_queue_db

    drive = FakeDrive({"day10.json": _request()})
    seen = []

    def draft_day(link):
        seen.append(link)
        return False

    outcomes, calls = _run(tmp_path, drive, day_public=draft_day)
    assert seen == [DAY_10]
    assert [o.state for o in outcomes] == ["enqueued"], outcomes
    assert "is not public yet" in outcomes[0].reason and "approved" in outcomes[0].reason
    assert len(_rows(tmp_path)) == 3 and calls
    [alert] = _day_alerts(tmp_path)
    assert alert["project"].startswith("day-reel-") and alert["day_link"] == DAY_10
    assert alert["cause"] == "pending" and DAY_10 in alert["reason"]
    # At its slot the gate still reads the site: a draft day holds the reel there.
    conn = open_queue_db(tmp_path / "queue")
    try:
        row = dict(conn.execute("SELECT * FROM deliveries LIMIT 1").fetchone())
        day_reel_gate.approve(
            conn, row["project_name"], media_sha256=day_reel_gate.render_sha256(row),
            evidence=RECEIPT, now="2026-11-25T23:30:00+00:00",
        )  # fmt: skip
        held = day_reel_gate.hold_reason(conn, row, day_public=draft_day)
        assert held and "is not public yet" in held
    finally:
        conn.close()


def test_a_day_that_cant_be_read_is_alerted_at_queue_time_and_says_why(tmp_path):
    drive = FakeDrive({"day10.json": _request()})

    def unreadable(link):
        raise day_reels.JournalDayUnknownError("reading the site failed (timeout)")

    outcomes, calls = _run(tmp_path, drive, day_public=unreadable)
    assert [o.state for o in outcomes] == ["enqueued"]
    assert "could not read whether its journal day" in outcomes[0].reason
    [alert] = _day_alerts(tmp_path)
    assert "timeout" in alert["reason"]


def test_the_default_check_is_the_site_read(tmp_path, monkeypatch):
    """Without ``day_public`` the run uses :func:`day_reels.journal_day_public`."""
    monkeypatch.setattr(day_reels, "journal_day_public", lambda link, timeout_s=20.0: False)
    outcomes, _ = _run(tmp_path, FakeDrive({"day10.json": _request()}))
    assert [o.state for o in outcomes] == ["enqueued"]
    assert [a["day_link"] for a in _day_alerts(tmp_path)] == [DAY_10]


class _Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _site(monkeypatch, answer):
    """Every opener answers ``answer(request)``; returns the requests it saw."""
    seen = []

    class Opener:
        def open(self, request, timeout=None):
            seen.append(request)
            return answer(request)

    monkeypatch.setattr(day_reels.urllib.request, "build_opener", lambda *h: Opener())
    return seen


def test_the_site_read_is_unsigned_and_finds_a_public_day(monkeypatch):
    body = json.dumps({"days": {"10": {"heading": "Day 10", "photos": []}}}).encode()
    seen = _site(monkeypatch, lambda request: _Response(body))
    assert _REAL_DAY_PUBLIC(DAY_10) is True
    (request,) = seen
    assert request.full_url == f"{day_reels.JOURNAL_SITE}/api/journal/ireland-2026-11"
    assert not any(k.lower().startswith("x-journal") for k in request.headers), (
        "a signed read would see drafts: the check must read as a visitor"
    )


def test_a_day_missing_from_the_public_read_is_not_public(monkeypatch):
    # The site hides a draft day from an unsigned read; a day not saved is absent too.
    body = json.dumps({"days": {"9": {"heading": "Day 9", "photos": []}}}).encode()
    _site(monkeypatch, lambda request: _Response(body))
    assert _REAL_DAY_PUBLIC(DAY_10) is False


def test_a_trip_the_site_does_not_know_is_not_public(monkeypatch):
    def not_found(request):
        raise urllib.error.HTTPError(request.full_url, 404, "not found", {}, None)

    _site(monkeypatch, not_found)
    assert _REAL_DAY_PUBLIC(DAY_10) is False


@pytest.mark.parametrize(
    "answer",
    [
        lambda request: (_ for _ in ()).throw(
            urllib.error.HTTPError(request.full_url, 503, "down", {}, None)
        ),
        lambda request: (_ for _ in ()).throw(
            urllib.error.HTTPError(request.full_url, 302, "moved", {}, None)
        ),
        lambda request: (_ for _ in ()).throw(OSError("connection reset")),
        lambda request: _Response(b"<html>a page, not the API</html>"),
        lambda request: _Response(b'{"days": []}'),
    ],
    ids=["server-error", "redirect", "network", "not-json", "no-days"],
)
def test_anything_unreadable_is_unknown_never_public(monkeypatch, answer):
    _site(monkeypatch, answer)
    with pytest.raises(day_reels.JournalDayUnknownError):
        _REAL_DAY_PUBLIC(DAY_10)


def test_a_link_to_no_journey_day_is_unknown(monkeypatch):
    seen = _site(monkeypatch, lambda request: _Response(b'{"days": {}}'))
    with pytest.raises(day_reels.JournalDayUnknownError):
        _REAL_DAY_PUBLIC("https://gomoveshift.com/about/#day-3")
    assert seen == [], "nothing is fetched for a link that names no journey day"
