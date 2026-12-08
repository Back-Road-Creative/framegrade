"""No alert can be lost (plan unit U5): every refusal and hold the code can record reaches
the owner's phone, and a missing push address is an error that is retried and reported,
never a delivery.

* A refusal is written to its request ledger the moment it happens; if the run then dies
  (a Drive read error on a later request, a crash), it must still be pushed next run.
* A Drive read error is itself pushed, once per failure, until a run reads the folder.
* A destination that cannot take a push never counts as sent, and the run says so.
* One test walks every alert kind and request state the code defines.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers import day_reels as handler
from gomoveshift.console import notify
from gomoveshift.publishing import day_reel_gate, day_reel_request_alerts as alerts, queue_time
from gomoveshift.publishing.day_reels import DriveReadError, Outcome

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def phone(tmp_path, monkeypatch):
    """The notify call stubbed: every push lands in ``pushes``; nothing touches a network."""
    pushes = []
    monkeypatch.setattr(
        notify, "notify", lambda event, ident, status: pushes.append((event, ident, status)) or True
    )
    monkeypatch.setenv("GMS_CONSOLE_DATA_DIR", str(tmp_path / "console"))
    return pushes


def _ledger(state_dir, key, doc):
    path = state_dir / "requests" / f"{key}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))
    return path


# --- a refusal written to the ledger is pushed even when the run never returned it -------


def test_a_refusal_in_the_ledger_is_pushed_though_the_run_returned_no_outcomes(tmp_path, phone):
    _ledger(tmp_path, "r1", {"name": "local:r1.json", "state": "refused", "reason": "no flag"})
    handler._push_request_alerts(tmp_path, [], NOW.isoformat())
    [(event, ident, status)] = phone
    assert event == "day_reel_held" and ident == {"project": "local:r1.json"}
    assert "refused and will not post" in status and "no flag" in status
    phone.clear()
    handler._push_request_alerts(tmp_path, [], NOW.isoformat())
    assert phone == []  # once


def test_a_refusal_in_the_ledger_and_in_the_outcomes_is_one_push(tmp_path, phone):
    _ledger(tmp_path, "r2", {"name": "local:r2.json", "state": "refused", "reason": "x"})
    handler._push_request_alerts(
        tmp_path, [Outcome("local:r2.json", "refused", "x")], NOW.isoformat()
    )
    assert len(phone) == 1


def test_an_old_refusal_from_before_the_alerts_is_not_pushed_now(tmp_path, phone):
    import os

    path = _ledger(tmp_path, "r3", {"name": "local:r3.json", "state": "refused", "reason": "x"})
    old = NOW.timestamp() - (alerts.LEDGER_LOOKBACK.total_seconds() + 3600)
    os.utime(path, (old, old))
    handler._push_request_alerts(tmp_path, [], NOW.isoformat())
    assert phone == []


# --- a Drive read error, or a crash before the push step, is pushed -------------------------


def _wire_run(monkeypatch, tmp_path, process):
    monkeypatch.setattr(handler, "gms_data_home", lambda: tmp_path / "data")
    monkeypatch.setattr(handler, "local_inbox_dir", lambda: tmp_path / "inbox")
    monkeypatch.setattr(handler, "LocalInbox", lambda path: "local")
    monkeypatch.setattr(handler, "credentials_path", lambda: tmp_path / "creds.enc")
    (tmp_path / "creds.enc").write_text("x")
    monkeypatch.setattr(handler, "_decrypt", lambda path: {"folder_id": "f", "rclone_token": "t"})
    monkeypatch.setattr(handler, "RcloneDrive", lambda **kw: "drive")
    monkeypatch.setattr(handler, "process_requests", process)
    config = SimpleNamespace(
        seo=SimpleNamespace(storage_path=str(tmp_path / "s"), credentials_dir=str(tmp_path / "c")),
        photos=None,
    )
    return config


def _args():
    return SimpleNamespace(action="process", apply=True)


def test_a_drive_read_error_mid_run_is_pushed_and_the_earlier_refusal_too(
    tmp_path, phone, monkeypatch
):
    def process(source, **kw):
        if source == "local":
            return [Outcome("local:r4.json", "refused", "bad text")]
        raise DriveReadError("rclone lsjson failed: token expired")

    config = _wire_run(monkeypatch, tmp_path, process)
    assert handler.cmd_day_reels(_args(), config) == 1
    texts = sorted(status for _event, _ident, status in phone)
    assert any("refused and will not post" in t and "bad text" in t for t in texts)
    assert any("could not be read" in t and "token expired" in t for t in texts)
    phone.clear()
    assert handler.cmd_day_reels(_args(), config) == 1  # same failure: not pushed again
    assert phone == []


def test_a_crash_before_the_push_step_still_pushes_what_the_run_had_written(
    tmp_path, phone, monkeypatch
):
    def process(source, **kw):
        _ledger(
            tmp_path / "data" / "day_reels",
            "r5",
            {"name": "local:r5.json", "state": "refused", "reason": "location left in"},
        )
        raise RuntimeError("boom")

    config = _wire_run(monkeypatch, tmp_path, process)
    with pytest.raises(RuntimeError, match="boom"):
        handler.cmd_day_reels(_args(), config)
    texts = [status for _event, _ident, status in phone]
    assert any("location left in" in t for t in texts)
    assert any("RuntimeError" in t for t in texts)


def test_a_failure_that_clears_is_pushed_again_if_it_returns(tmp_path, phone):
    now = NOW.isoformat()
    alerts.note_failure(tmp_path, "drive", "down", now)
    alerts.push_due(tmp_path, NOW, lambda alert, text: True)
    alerts.clear_failure(tmp_path, "drive")
    alerts.note_failure(tmp_path, "drive", "down again", now)
    assert len(alerts.due(tmp_path, NOW)) == 1


# --- a missing push address is an error, retried and reported --------------------------------


def test_unavailable_alerts_stay_unsent_are_retried_and_reported(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(notify, "_resolve_destination", lambda: ("", None))
    monkeypatch.setenv("GMS_CONSOLE_DATA_DIR", str(tmp_path / "console"))
    _ledger(tmp_path, "r6", {"name": "local:r6.json", "state": "refused", "reason": "x"})
    for _ in range(2):  # every cycle: not sent, not forgotten, said out loud
        handler._push_request_alerts(tmp_path, [], NOW.isoformat())
        out = capsys.readouterr().out
        assert "not pushed" in out and "no phone push destination" in out
        assert len(alerts.due(tmp_path, NOW)) == 1
    status = notify.outbox_status(tmp_path / "console")
    assert status["pending"] == 1 and status["unavailable"] >= 2


def test_a_send_that_answers_nothing_is_not_a_delivery(tmp_path):
    assert notify._deliver(tmp_path, "b", "k", lambda: None) is False  # noqa: SLF001
    assert notify.outbox_status(tmp_path)["pending"] == 1


# --- every reason has a message and a push path ----------------------------------------------


def test_every_alert_kind_has_words_and_reaches_the_phone():
    """From the code's own registries: a kind either is pushed, or names the push that
    covers it; and each kind's push reads as plain words, never the generic fallback."""
    for kind in queue_time.ALERT_KINDS:
        if kind not in queue_time.PUSH_KINDS:
            assert kind in queue_time.PUSHED_ELSEWHERE, f"{kind} reaches no phone"
            assert queue_time.PUSHED_ELSEWHERE[kind].strip()
        if kind == queue_time.SLOT_MISSED:
            continue  # its own event, ``queue_slot_missed``
        title, body, _extras = notify._readable(  # noqa: SLF001
            "queue_alert", {"kind": kind, "project": "p"}, "why it happened"
        )
        assert not title.endswith("needs a look"), f"{kind} has no message text"
        assert "why it happened" in body
    assert set(queue_time.PUSHED_ELSEWHERE) <= set(queue_time.ALERT_KINDS)


def test_every_problem_code_becomes_an_alert_that_reaches_the_phone():
    codes = set(day_reel_gate.OWNER_CODES) | {
        "slot", "place_label", "privacy", "record", "content", "reel_spacing",
    }  # fmt: skip
    for code in sorted(codes):
        kind = queue_time.alert_kind(queue_time.Problem(code, "why"))
        assert kind in queue_time.PUSH_KINDS or kind in queue_time.PUSHED_ELSEWHERE, code


def test_every_request_state_the_alerts_record_has_words_and_is_pushed(tmp_path):
    for state in alerts.ALERTED_STATES:
        alerts.note(
            tmp_path, [Outcome(f"local:{state}.json", state, "why")], "2026-12-01T00:00:00+00:00"
        )
    texts = []
    alerts.push_due(tmp_path, NOW, lambda alert, text: texts.append(text) or True)
    assert len(texts) == len(alerts.ALERTED_STATES)
    assert all("why" in t for t in texts)
