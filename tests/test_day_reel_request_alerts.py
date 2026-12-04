"""A day reel refused, or held too long, before it is queued reaches the phone (found by
the rehearsal's drills, 2026-12-04: a refusal only printed a cron-log line)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from gomoveshift.publishing import day_reel_request_alerts as alerts
from gomoveshift.publishing.day_reels import Outcome

NOW = datetime(2026, 12, 4, 23, 0, tzinfo=timezone.utc)


def _push(state_dir, now, ok=True):
    sent = []

    def send(alert, text):
        sent.append(text)
        return ok

    alerts.push_due(state_dir, now, send)
    return sent


def test_a_refusal_is_pushed_at_once_and_only_once(tmp_path):
    alerts.note(
        tmp_path, [Outcome("local:r1.json", "refused", "privacy render failed: x")], NOW.isoformat()
    )
    [text] = _push(tmp_path, NOW)
    assert "refused and will not post" in text and "privacy render failed" in text
    alerts.note(tmp_path, [Outcome("local:r1.json", "done", "refused earlier")], NOW.isoformat())
    assert _push(tmp_path, NOW + timedelta(hours=1)) == []


def test_a_hold_is_pushed_once_it_has_lasted_the_grace(tmp_path):
    held = [Outcome("local:r2.json", "held", "the day is not public")]
    alerts.note(tmp_path, held, NOW.isoformat())
    assert _push(tmp_path, NOW + timedelta(minutes=30)) == []
    later = NOW + alerts.HOLD_ALERT_AFTER
    alerts.note(tmp_path, held, later.isoformat())
    [text] = _push(tmp_path, later)
    assert "held since" in text and "not public" in text
    alerts.note(tmp_path, held, (later + timedelta(hours=1)).isoformat())
    assert _push(tmp_path, later + timedelta(hours=1)) == []


def test_an_undelivered_push_is_tried_again_and_a_cleared_hold_is_forgotten(tmp_path):
    held = [Outcome("local:r3.json", "held", "photo post not live")]
    alerts.note(tmp_path, held, NOW.isoformat())
    late = NOW + timedelta(hours=3)
    assert len(_push(tmp_path, late, ok=False)) == 1
    assert len(_push(tmp_path, late)) == 1  # retried, then delivered
    alerts.note(tmp_path, [Outcome("local:r3.json", "enqueued", "queued")], late.isoformat())
    alerts.note(tmp_path, held, (late + timedelta(hours=1)).isoformat())
    assert _push(tmp_path, late + timedelta(hours=1)) == []  # a new hold waits its grace


def test_day_reels_apply_pushes_through_the_notify_outbox(tmp_path, monkeypatch, capsys):
    from gomoveshift.cli.handlers import day_reels as handler

    pushes = []
    monkeypatch.setattr(
        "gomoveshift.console.notify.notify",
        lambda event, ident, status: pushes.append((event, ident, status)) or True,
    )
    monkeypatch.setenv("GMS_CONSOLE_DATA_DIR", str(tmp_path / "console"))
    handler._push_request_alerts(
        tmp_path, [Outcome("local:r4.json", "refused", "location metadata")], NOW.isoformat()
    )
    [(event, ident, status)] = pushes
    assert event == "day_reel_held" and ident == {"project": "local:r4.json"}
    assert "pushed 1 alert" in capsys.readouterr().out
