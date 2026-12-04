"""The spend line on the proof receipt (``publishing/post_receipt_spend.py``): it reads
the ledger by the day's run id, sums only what was measured, and says what was not
counted. Nothing is estimated."""

from __future__ import annotations

import json

import pytest

from gomoveshift.publishing import post_receipt_spend as spend
from gomoveshift.publishing import post_receipt_store as store

from post_receipt_fakes import DAY_LINK, NOW, all_stories, fake_visual, queue_conn, readers
from post_receipt_fakes import seed_item

RUN = "journal:some-trip/day-4"  # the run id DAY_LINK names


@pytest.fixture
def conn(tmp_path):
    yield from queue_conn(tmp_path)


def _line(step, inp=100, out=50, usd=0.01, run_id=RUN, **over):
    return {
        "run_id": run_id, "step": step, "model": "a-model", "input_tokens": inp,
        "output_tokens": out, "usd": usd, "at": NOW.isoformat(), **over,
    }  # fmt: skip


def _ledger(tmp_path, *lines, raw=()):
    path = spend.ledger_path(tmp_path / "seo")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(line) + "\n" for line in lines) + "".join(raw), encoding="utf-8"
    )
    return path


def test_the_run_id_is_the_journal_days_own_name():
    assert spend.run_id_of(DAY_LINK) == RUN
    assert spend.run_id_of("https://journal.invalid/journeys/a-b/#day-012") == "journal:a-b/day-12"
    assert spend.run_id_of(None) is None
    assert spend.run_id_of("https://journal.invalid/about/") is None


def test_the_ledger_sits_next_to_the_queue(tmp_path):
    assert spend.ledger_path(tmp_path) == tmp_path / "ledger" / "spend.jsonl"


def test_every_measured_call_of_the_run_is_summed_and_other_runs_are_not(tmp_path):
    path = _ledger(
        tmp_path,
        _line("journal_draft", 1000, 200, 0.012),
        _line("journal_draft", 500, 100, 0.006),  # a retry is its own call
        _line("photo_captions", 300, 60, 0.003),
        _line("journal_draft", 9999, 9999, 9.0, run_id="journal:some-trip/day-5"),
    )
    block = spend.spend_for(path, DAY_LINK)
    assert block["run_id"] == RUN
    assert block["totals"] == {
        "calls_counted": 3, "tokens": 2160, "usd": 0.021, "not_counted": [],
    }  # fmt: skip
    assert block["line"] == "Spend: 2,160 tokens, $0.0210"


@pytest.mark.parametrize(
    "over",
    [{"usd": None}, {"input_tokens": None}, {"output_tokens": None}, {"usd": "0.01"},
     {"input_tokens": -3}, {"usd": True}],
    ids=["no-price", "no-input", "no-output", "price-as-text", "negative", "bool"],
)  # fmt: skip
def test_a_call_without_tokens_or_a_price_is_not_counted_never_estimated(tmp_path, over):
    path = _ledger(
        tmp_path, _line("journal_draft", 1000, 200, 0.012), _line("photo_captions", **over)
    )
    block = spend.spend_for(path, DAY_LINK)
    assert block["totals"]["tokens"] == 1200  # the unmeasured call adds nothing
    assert block["totals"]["usd"] == 0.012
    assert block["line"] == (
        "Spend: 1,200 tokens, $0.0120, plus 1 step not counted (photo_captions)"
    )


def test_an_expected_step_with_no_record_is_not_counted(tmp_path):
    path = _ledger(tmp_path, _line("journal_draft", 1000, 200, 0.012))
    block = spend.spend_for(path, DAY_LINK)
    assert block["totals"]["not_counted"] == ["photo_captions"]
    assert block["line"].endswith(", plus 1 step not counted (photo_captions)")


def test_several_steps_not_counted_are_each_named(tmp_path):
    path = _ledger(
        tmp_path, _line("journal_draft", 10, 5, 0.001), _line("motion", usd=None),
    )  # fmt: skip
    line = spend.spend_for(path, DAY_LINK)["line"]
    assert line == "Spend: 15 tokens, $0.0010, plus 2 steps not counted (motion, photo_captions)"


def test_a_missing_ledger_reads_not_counted(tmp_path):
    block = spend.spend_for(spend.ledger_path(tmp_path / "seo"), DAY_LINK)
    assert block["line"] == "Spend: not counted"
    assert block["why"] == "ledger file missing"
    assert block["totals"] is None


def test_no_day_link_reads_not_counted(tmp_path):
    path = _ledger(tmp_path, _line("journal_draft"))
    block = spend.spend_for(path, None)
    assert block["line"] == "Spend: not counted"
    assert block["run_id"] is None


def test_a_run_with_nothing_measured_names_its_steps_and_shows_no_total(tmp_path):
    path = _ledger(tmp_path, _line("journal_draft", usd=None))
    block = spend.spend_for(path, DAY_LINK)
    assert block["totals"]["tokens"] is None and block["totals"]["usd"] is None
    assert block["line"] == "Spend: not counted (journal_draft, photo_captions)"
    assert spend.spend_for(_ledger(tmp_path), DAY_LINK)["line"] == (
        "Spend: not counted (journal_draft, photo_captions)"
    )


def test_an_unreadable_line_is_skipped(tmp_path):
    path = _ledger(
        tmp_path, _line("journal_draft", 10, 5, 0.001), _line("photo_captions", 1, 1, 0.0001),
        raw=("{not json\n", "[1, 2]\n"),
    )  # fmt: skip
    assert spend.spend_for(path, DAY_LINK)["line"] == "Spend: 17 tokens, $0.0011"


def test_an_unreadable_ledger_reads_not_counted(tmp_path):
    path = spend.ledger_path(tmp_path / "seo")
    path.mkdir(parents=True)  # a folder where the file should be
    block = spend.spend_for(path, DAY_LINK)
    assert block["line"] == "Spend: not counted"
    assert block["why"].startswith("ledger unreadable")


def test_the_stored_receipt_carries_the_spend_line_and_it_never_turns_red(conn, tmp_path):
    seed_item(conn, tmp_path)
    _ledger(tmp_path, _line("journal_draft", 1000, 200, 0.012))
    result = store.run_due_receipts(
        conn, storage_path=tmp_path / "seo", readers=readers(), now=NOW,
        story_needed_for=all_stories, visual=fake_visual, sleep=lambda s: None,
    )  # fmt: skip
    assert result.written == 1 and result.red == 0
    (receipt,) = store.stored(conn, latest=True)
    assert receipt["spend"]["run_id"] == RUN
    assert receipt["verdict"] == "green"
    name = store._safe_name(receipt["source"], receipt["project"], receipt["short_index"])
    summary = (store.receipts_dir(tmp_path / "seo") / f"{name}.txt").read_text()
    assert summary.splitlines()[2] == (
        "Spend: 1,200 tokens, $0.0120, plus 1 step not counted (photo_captions)"
    )


def test_a_receipt_with_no_ledger_says_not_counted(conn, tmp_path):
    seed_item(conn, tmp_path)
    store.run_due_receipts(
        conn, storage_path=tmp_path / "seo", readers=readers(), now=NOW,
        story_needed_for=all_stories, visual=fake_visual, sleep=lambda s: None,
    )  # fmt: skip
    (receipt,) = store.stored(conn, latest=True)
    assert receipt["spend"]["line"] == "Spend: not counted"
    assert receipt["verdict"] == "green"
