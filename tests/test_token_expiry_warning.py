"""A week before a publishing token expires, one push; never twice for one expiry date."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from gomoveshift.publishing import token_expiry, token_expiry_warning

NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)


def _row(days: int, what="user token", platform="meta") -> dict:
    when = NOW + timedelta(days=days, hours=1)
    return {
        "platform": platform,
        "what": what,
        "expires_at": when.date().isoformat(),
        "days_left": days,
        "fix": "re-create the Meta credential record",
    }


@pytest.fixture
def rows(monkeypatch):
    box: list[dict] = []
    monkeypatch.setattr(token_expiry, "token_expiry_report", lambda **kw: list(box))
    return box


@pytest.fixture
def sent():
    out: list[tuple[str, str]] = []
    return out


def _run(tmp_path, sent, now=NOW, ok=True):
    def send(key, text):
        sent.append((key, text))
        return ok

    return token_expiry_warning.push_token_expiry_warnings(tmp_path, send, now=now)


def test_six_days_out_pushes_once_then_not_again_same_day(tmp_path, rows, sent):
    rows.append(_row(6))
    assert _run(tmp_path, sent) == 1
    assert len(sent) == 1
    text = sent[0][1]
    assert "meta user token" in text and "expires in 6 day(s)" in text
    assert "re-create the Meta credential record" in text
    assert _run(tmp_path, sent) == 0
    assert len(sent) == 1


def test_next_day_same_expiry_is_not_pushed_again(tmp_path, rows, sent):
    rows.append(_row(6))
    _run(tmp_path, sent)
    rows[:] = [_row(5)]
    rows[0]["expires_at"] = _row(6)["expires_at"]
    assert _run(tmp_path, sent, now=NOW + timedelta(days=1)) == 0
    assert len(sent) == 1


def test_ten_days_out_pushes_nothing(tmp_path, rows, sent):
    rows.append(_row(10))
    assert _run(tmp_path, sent) == 0
    assert sent == []


def test_new_expiry_date_after_refresh_is_warned_again(tmp_path, rows, sent):
    rows.append(_row(6))
    _run(tmp_path, sent)
    rows[:] = [_row(6)]
    rows[0]["expires_at"] = "2027-03-01"
    assert _run(tmp_path, sent, now=NOW + timedelta(days=1)) == 1


def test_expired_token_is_pushed(tmp_path, rows, sent):
    rows.append(_row(-1))
    assert _run(tmp_path, sent) == 1
    assert "has expired" in sent[0][1]


def test_unreadable_expiry_is_reported_once(tmp_path, rows, sent):
    rows.append({"platform": "tiktok", "what": "refresh token", "status": "unreadable"})
    assert _run(tmp_path, sent) == 1
    assert "could not be read" in sent[0][1]
    assert _run(tmp_path, sent, now=NOW + timedelta(days=1)) == 0
    assert len(sent) == 1


def test_missing_record_is_not_pushed(tmp_path, rows, sent):
    rows.append({"platform": "tiktok", "what": "refresh token", "status": "missing"})
    rows.append({"platform": "meta", "what": "user token", "status": "never"})
    assert _run(tmp_path, sent) == 0


def test_undelivered_push_is_retried_next_pass(tmp_path, rows, sent):
    rows.append(_row(3))
    assert _run(tmp_path, sent, ok=False) == 0
    assert _run(tmp_path, sent) == 1
    assert len(sent) == 2


def test_each_token_gets_its_own_push(tmp_path, rows, sent):
    rows += [_row(2), _row(3, what="Instagram data access"), _row(4, "refresh token", "tiktok")]
    assert _run(tmp_path, sent) == 3


def test_drain_hook_sends_through_notify_outbox(tmp_path, rows, monkeypatch):
    from types import SimpleNamespace

    from gomoveshift.cli.handlers import dispatch_queue
    from gomoveshift.console import notify

    calls = []
    monkeypatch.setattr(notify, "notify", lambda ev, ident, text: calls.append((ev, text)) or True)
    rows.append(_row(2))
    config = SimpleNamespace(seo=SimpleNamespace(credentials_dir=str(tmp_path / "cred")))
    assert dispatch_queue.push_token_expiry_alerts(config, data_dir=tmp_path, now=NOW) == 1
    assert calls[0][0] == "token_expiry"
    assert dispatch_queue.push_token_expiry_alerts(config, data_dir=tmp_path, now=NOW) == 0
