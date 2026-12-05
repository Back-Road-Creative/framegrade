"""The spend line on the proof receipt (``publishing/post_receipt_spend.py``): it reads
the spend ledger ``gomoveshift/spend.py`` writes, by the day's run id. Nothing is
estimated."""

from __future__ import annotations

import pytest

from gomoveshift import spend
from gomoveshift.publishing import post_receipt_spend as receipt_spend
from gomoveshift.publishing import post_receipt_store as store

from post_receipt_fakes import DAY_LINK, NOW, all_stories, fake_visual, queue_conn, readers
from post_receipt_fakes import seed_item

RUN = "journal:some-trip/day-4"  # the run id DAY_LINK names


@pytest.fixture
def conn(tmp_path):
    yield from queue_conn(tmp_path)


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "ledger" / "spend.jsonl"
    monkeypatch.setenv(spend.LEDGER_ENV, str(path))
    monkeypatch.delenv(spend.RUN_ENV, raising=False)
    return path


def _call(step="journal_draft", inp=1000, out=200, usd=0.012, run=RUN):
    with spend.run_scope(run):
        spend.record_usage(step, "a-model", {"input_tokens": inp, "output_tokens": out, "usd": usd})


def test_the_run_id_is_the_journal_days_own_name():
    assert receipt_spend.run_id_of(DAY_LINK) == RUN
    link = "https://journal.invalid/journeys/a-b/#day-012"
    assert receipt_spend.run_id_of(link) == "journal:a-b/day-12"
    assert receipt_spend.run_id_of(None) is None
    assert receipt_spend.run_id_of("https://journal.invalid/about/") is None


def test_the_run_is_summed_from_the_recorders_own_totals(ledger):
    _call()
    _call(inp=500, out=100, usd=0.006)  # a retry is its own call
    _call("photo_captions", 300, 60, 0.003)
    _call(inp=9999, out=9999, usd=9.0, run="journal:some-trip/day-5")
    block = receipt_spend.spend_for(DAY_LINK)
    assert block["run_id"] == RUN and block["ledger"] == str(ledger)
    assert block["totals"] == spend.totals(run=RUN)
    assert block["line"] == "Spend: " + spend.summary_line(spend.totals(run=RUN))
    assert block["line"].startswith("Spend: 2,160 tokens")


def test_a_step_the_ledger_could_not_measure_is_said_not_counted(ledger):
    _call()
    with spend.run_scope(RUN):
        spend.not_counted("photo_captions", "no usage in the reply")
    line = receipt_spend.spend_for(DAY_LINK)["line"]
    assert line.startswith("Spend: 1,200 tokens") and line.endswith("1 step not counted")


def test_an_unpriced_call_is_counted_in_tokens_and_said_unpriced(ledger):
    _call(usd=None)
    line = receipt_spend.spend_for(DAY_LINK)["line"]
    assert "1,200 tokens" in line and "1 call with no price" in line


def test_the_expected_draft_step_with_no_line_is_not_counted(ledger):
    _call("photo_captions", 300, 60, 0.003)
    block = receipt_spend.spend_for(DAY_LINK)
    assert block["missing_steps"] == ["journal_draft"]
    assert block["line"].endswith(", journal_draft not counted (no line)")
    assert block["line"].startswith("Spend: 360 tokens")


def test_a_run_with_no_model_call_shows_zero_not_not_counted(ledger):
    _call(inp=0, out=0, usd=0)  # what journal-day records for --ai none
    line = receipt_spend.spend_for(DAY_LINK)["line"]
    assert line.startswith("Spend: 0 tokens") and "not counted" not in line


def test_a_missing_ledger_reads_not_counted(ledger):
    block = receipt_spend.spend_for(DAY_LINK)
    assert block["line"] == "Spend: not counted"
    assert block["why"] == "ledger file missing" and block["totals"] is None


def test_no_day_link_or_no_line_for_the_run_reads_not_counted(ledger):
    _call(run="journal:other-trip/day-1")
    assert receipt_spend.spend_for(None)["line"] == "Spend: not counted"
    block = receipt_spend.spend_for(DAY_LINK)
    assert block["line"] == "Spend: not counted" and block["why"] == "no line for this run"


def test_an_unreadable_ledger_reads_not_counted(ledger):
    ledger.mkdir(parents=True)  # a folder where the file should be
    block = receipt_spend.spend_for(DAY_LINK)
    assert block["line"] == "Spend: not counted"
    assert block["why"].startswith("ledger unreadable")


def test_the_stored_receipt_carries_the_spend_line_and_it_never_turns_red(conn, tmp_path, ledger):
    seed_item(conn, tmp_path)
    _call()
    result = store.run_due_receipts(
        conn, storage_path=tmp_path / "seo", readers=readers(), now=NOW,
        story_needed_for=all_stories, visual=fake_visual, sleep=lambda s: None,
    )  # fmt: skip
    assert result.written == 1 and result.red == 0
    (receipt,) = store.stored(conn, latest=True)
    assert receipt["spend"]["run_id"] == RUN and receipt["verdict"] == "green"
    name = store._safe_name(receipt["source"], receipt["project"], receipt["short_index"])
    summary = (store.receipts_dir(tmp_path / "seo") / f"{name}.txt").read_text()
    assert summary.splitlines()[2] == "Spend: " + spend.summary_line(spend.totals(run=RUN))


def test_a_receipt_with_no_ledger_says_not_counted(conn, tmp_path, ledger):
    seed_item(conn, tmp_path)
    store.run_due_receipts(
        conn, storage_path=tmp_path / "seo", readers=readers(), now=NOW,
        story_needed_for=all_stories, visual=fake_visual, sleep=lambda s: None,
    )  # fmt: skip
    (receipt,) = store.stored(conn, latest=True)
    assert receipt["spend"]["line"] == "Spend: not counted"
    assert receipt["verdict"] == "green"
