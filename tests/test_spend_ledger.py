"""The spend ledger writer (``gomoveshift/spend_ledger.py``): one line per model call,
nulls where the call did not say, never an estimate."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from gomoveshift import spend_ledger as sl
from gomoveshift.publishing import post_receipt_spend as receipt_spend

AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
RUN = "journal:some-trip/day-4"


def _lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_one_line_per_call_in_the_record_shape(tmp_path):
    path = sl.ledger_path(tmp_path)
    usage = {"input_tokens": 1000, "output_tokens": 200}
    assert sl.record_usage(RUN, "journal_draft", "m-1", usage, 0.012, path=path,
                           backend="api", now=AT)  # fmt: skip
    sl.record_usage(RUN, "journal_draft", "m-1", usage, 0.012, path=path, backend="api", now=AT)
    first, second = _lines(path)
    assert first == second == {
        "run_id": RUN, "step": "journal_draft", "model": "m-1", "backend": "api",
        "input_tokens": 1000, "output_tokens": 200, "usd": 0.012, "at": AT.isoformat(),
    }  # fmt: skip


def test_prompt_cache_tokens_count_as_input_and_are_kept(tmp_path):
    usage = {
        "input_tokens": 10, "output_tokens": 300, "cache_creation_input_tokens": 2000,
        "cache_read_input_tokens": 15000, "service_tier": "standard",
    }  # fmt: skip
    line = sl.usage_line(RUN, "journal_draft", "haiku", usage, 0.02, now=AT)
    assert line["input_tokens"] == 17010
    assert line["cache_creation_input_tokens"] == 2000
    assert line["cache_read_input_tokens"] == 15000
    assert "service_tier" not in line


@pytest.mark.parametrize(
    "usage, cost, missing",
    [
        (None, None, {"input_tokens", "output_tokens", "usd"}),
        ({"input_tokens": 5, "output_tokens": 1}, None, {"usd"}),
        ({"output_tokens": 1}, 0.1, {"input_tokens"}),
        ({"input_tokens": 5, "output_tokens": 1, "cache_read_input_tokens": None}, 0.1,
         {"input_tokens"}),
        ({"input_tokens": "5", "output_tokens": True}, "0.1", {"input_tokens", "output_tokens", "usd"}),
    ],
    ids=["no-usage", "no-price", "no-input", "unreadable-cache", "wrong-types"],
)  # fmt: skip
def test_what_the_call_did_not_say_is_null_never_estimated(usage, cost, missing):
    line = sl.usage_line(RUN, "photo_captions", "m", usage, cost, now=AT)
    assert {k for k in ("input_tokens", "output_tokens", "usd") if line[k] is None} == missing


def test_nothing_is_written_without_a_ledger_or_a_run_id(tmp_path):
    assert sl.record_usage(RUN, "s", "m", {}, path=None) is None
    path = tmp_path / "spend.jsonl"
    assert sl.record_usage(None, "s", "m", {}, path=path) is None
    assert not path.exists()


def test_a_ledger_that_cannot_be_written_never_fails_the_step(tmp_path):
    path = tmp_path / "ledger"
    path.mkdir()  # a folder where the file should be
    assert sl.record_usage(RUN, "s", "m", {}, path=path) is None


def test_the_ledger_comes_from_the_env_else_an_absolute_storage_path(tmp_path, monkeypatch):
    monkeypatch.delenv(sl.LEDGER_ENV, raising=False)
    config = SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path)))
    assert sl.configured_ledger(config) == tmp_path / "ledger" / "spend.jsonl"
    assert (
        sl.configured_ledger(SimpleNamespace(seo=SimpleNamespace(storage_path="./data/seo")))
        is None
    )
    assert sl.configured_ledger(None) is None
    monkeypatch.setenv(sl.LEDGER_ENV, str(tmp_path / "x.jsonl"))
    assert sl.configured_ledger(config) == tmp_path / "x.jsonl"


def test_the_receipt_reads_what_the_writer_wrote(tmp_path):
    path = sl.ledger_path(tmp_path)
    assert receipt_spend.ledger_path(tmp_path) == path  # one definition of where
    sl.record_usage(RUN, "journal_draft", "m", {"input_tokens": 1000, "output_tokens": 200},
                    0.012, path=path, now=AT)  # fmt: skip
    sl.record_usage(RUN, "journal_draft", "m", {"input_tokens": 50, "output_tokens": 5},
                    None, path=path, now=AT)  # fmt: skip
    block = receipt_spend.spend_for(path, "https://journal.invalid/journeys/some-trip/#day-4")
    assert block["line"] == "Spend: 1,200 tokens, $0.0120, plus 1 step not counted (journal_draft)"
