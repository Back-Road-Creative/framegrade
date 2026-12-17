"""Every model call on the posting path lands in one spend ledger, per run.

JP 2026-12-04 23:37Z: "the tokens in total are counted from the beginning to the
end of the process so I can see my spend. Build that in."
"""

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from gomoveshift import spend
from gomoveshift.pipeline.photos.caption_generator import CaptionGenerator

PKG = Path(spend.__file__).resolve().parent


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "spend.jsonl"
    monkeypatch.setenv("GMS_SPEND_LEDGER", str(path))
    monkeypatch.setenv("GMS_RUN_ID", "a1b2c3d4e5f60718")
    return path


def _lines(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


def test_record_usage_writes_one_line_with_the_run_id(ledger):
    spend.record_usage(
        "journal_draft",
        "haiku",
        {"input_tokens": 1200, "output_tokens": 300, "usd": 0.004},
    )
    (line,) = _lines(ledger)
    assert line["run_id"] == "a1b2c3d4e5f60718"
    assert (line["step"], line["model"], line["counted"]) == ("journal_draft", "haiku", True)
    assert (line["input_tokens"], line["output_tokens"], line["usd"]) == (1200, 300, 0.004)
    assert re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", line["at"])


def test_cache_tokens_count_as_input(ledger):
    spend.record_usage(
        "photo_captions",
        "sonnet",
        {
            "input_tokens": 10,
            "cache_creation_input_tokens": 100,
            "cache_read_input_tokens": 1000,
            "output_tokens": 5,
        },
    )
    (line,) = _lines(ledger)
    assert line["input_tokens"] == 1110 and line["output_tokens"] == 5
    assert line["usd"] is None


def test_not_counted_never_guesses_a_number(ledger):
    spend.not_counted("cloud-session", "a cloud Claude session reports no usage here")
    (line,) = _lines(ledger)
    assert line["counted"] is False
    assert "input_tokens" not in line and "usd" not in line
    assert line["why"].startswith("a cloud Claude session")


def test_no_run_id_is_recorded_as_none(ledger, monkeypatch):
    monkeypatch.delenv("GMS_RUN_ID")
    spend.record_usage("photo_captions", "sonnet", {"input_tokens": 1, "output_tokens": 1})
    assert _lines(ledger)[0]["run_id"] is None


def test_a_ledger_write_failure_never_stops_the_post(tmp_path, monkeypatch, caplog):
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    monkeypatch.setenv("GMS_SPEND_LEDGER", str(blocker / "spend.jsonl"))
    spend.record_usage("photo_captions", "sonnet", {"input_tokens": 1, "output_tokens": 1})
    assert "spend ledger" in caplog.text


def test_totals_by_run_day_and_month(ledger):
    lines = [
        {
            "run_id": "r1",
            "at": "2026-12-05T08:00:00Z",
            "step": "journal_draft",
            "counted": True,
            "input_tokens": 100,
            "output_tokens": 10,
            "usd": 0.01,
        },
        {
            "run_id": "r1",
            "at": "2026-12-05T08:05:00Z",
            "step": "photo_captions",
            "counted": True,
            "input_tokens": 50,
            "output_tokens": 5,
            "usd": None,
        },
        {"run_id": "r1", "at": "2026-12-05T08:06:00Z", "step": "cloud-session", "counted": False},
        {
            "run_id": "r2",
            "at": "2026-12-06T08:00:00Z",
            "step": "journal_draft",
            "counted": True,
            "input_tokens": 7,
            "output_tokens": 3,
            "usd": 0.002,
        },
    ]
    ledger.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    run = spend.totals(run="r1")
    assert (run["input_tokens"], run["output_tokens"], run["calls"]) == (150, 15, 2)
    assert run["not_counted"] == 1 and run["unpriced"] == 1 and run["usd"] == 0.01
    assert spend.totals(day="2026-12-06")["input_tokens"] == 7
    month = spend.totals(month="2026-12")
    assert (month["input_tokens"], month["calls"], month["usd"]) == (157, 3, 0.012)


def test_totals_with_no_ledger_are_zero(tmp_path, monkeypatch):
    monkeypatch.setenv("GMS_SPEND_LEDGER", str(tmp_path / "none.jsonl"))
    t = spend.totals(run="r1")
    assert (t["input_tokens"], t["output_tokens"], t["calls"], t["not_counted"]) == (0, 0, 0, 0)


def test_summary_line_says_not_counted_instead_of_guessing():
    t = {
        "input_tokens": 150,
        "output_tokens": 15,
        "calls": 2,
        "usd": 0.01,
        "unpriced": 1,
        "not_counted": 1,
    }
    text = spend.summary_line(t)
    assert "165 tokens" in text and "1 step not counted" in text
    assert "1 call with no price" in text


def test_spend_cli_prints_json_totals(ledger, capsys):
    spend.record_usage(
        "journal_draft", "haiku", {"input_tokens": 9, "output_tokens": 1, "usd": 0.001}
    )
    from gomoveshift.cli import _COMMAND_MAP
    from gomoveshift.cli.parser import _build_parser

    args = _build_parser().parse_args(["spend", "--run", "a1b2c3d4e5f60718", "--json"])
    assert _COMMAND_MAP["spend"](args, None) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["input_tokens"] == 9 and out["calls"] == 1


# --- the call sites ----------------------------------------------------------


def test_journal_day_cli_backend_records_each_call(ledger):
    from gomoveshift.journal_day import ai

    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        body = "not json" if len(calls) == 1 else json.dumps({"x": 1})
        out = {
            "result": body,
            "total_cost_usd": 0.003,
            "usage": {"input_tokens": 40, "output_tokens": 4},
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")

    with patch.object(ai, "contact_sheet") as sheet:
        sheet.return_value = MagicMock()
        with pytest.raises(RuntimeError):
            ai.via_cli("notes", [], run=runner)
    lines = _lines(ledger)
    assert [x["step"] for x in lines] == ["journal_draft", "journal_draft"]
    assert all(x["model"] == "sonnet" and x["input_tokens"] == 40 for x in lines)
    assert lines[0]["usd"] == 0.003


@patch("subprocess.Popen")
def test_caption_call_asks_for_json_and_records_usage(mock_popen, ledger, tmp_path):
    proc = MagicMock(returncode=0)
    proc.communicate.return_value = (
        json.dumps(
            {
                "result": "[1, 2]",
                "total_cost_usd": 0.02,
                "usage": {"input_tokens": 500, "output_tokens": 50},
            }
        ),
        "",
    )
    mock_popen.return_value = proc
    gen = CaptionGenerator(caption_dir=tmp_path)
    assert gen._call_llm("prompt") == "[1, 2]"
    argv = mock_popen.call_args.args[0]
    assert argv[argv.index("--output-format") + 1] == "json"
    (line,) = _lines(ledger)
    assert (line["step"], line["model"], line["input_tokens"], line["usd"]) == (
        "photo_captions",
        gen.model,
        500,
        0.02,
    )


def test_every_claude_call_site_records_spend():
    """A new `claude -p` call that skips the ledger fails here, not on JP's bill."""
    call = re.compile(r"\[\s*(?:\"claude\"|claude)\s*,\s*\"-p\"")
    sites = [p for p in PKG.rglob("*.py") if call.search(p.read_text(encoding="utf-8"))]
    assert sites, "no claude -p call sites found: the pattern is stale"
    missing = [
        str(p.relative_to(PKG))
        for p in sites
        if "record_usage" not in p.read_text(encoding="utf-8")
    ]
    assert not missing, f"claude -p without spend.record_usage: {missing}"


def test_run_scope_beats_the_env_run_id(ledger):
    with spend.run_scope("journal:ireland-2026/day-20"):
        spend.record_usage("journal_draft", "haiku", {"input_tokens": 1, "output_tokens": 1})
    spend.record_usage("photo_captions", "sonnet", {"input_tokens": 1, "output_tokens": 1})
    first, second = _lines(ledger)
    assert first["run_id"] == "journal:ireland-2026/day-20"
    assert second["run_id"] == "a1b2c3d4e5f60718"
    assert first["schema"] == "gms.spend_ledger/v1"


def test_default_ledger_sits_beside_the_queue(monkeypatch, tmp_path):
    """The receipt reads <seo.storage_path>/ledger/spend.jsonl; the writer must agree."""
    monkeypatch.delenv("GMS_SPEND_LEDGER", raising=False)
    cfg = SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path / "seo")))
    with patch("gomoveshift.config.get_config", return_value=cfg):
        assert spend.ledger_path() == tmp_path / "seo" / "ledger" / "spend.jsonl"


def test_a_day_built_without_ai_records_a_measured_zero(ledger, tmp_path):
    """--ai none: the receipt shows 0 tokens for the day, not "not counted"."""
    from PIL import Image

    from gomoveshift.journal_day import build

    photos = tmp_path / "photos"
    photos.mkdir()
    Image.new("RGB", (64, 48), (90, 120, 150)).save(photos / "a.jpg")
    build.run(photos, "We walked the cliffs.", 20, tmp_path / "out", "ireland-2026", backend="none")
    (line,) = [x for x in _lines(ledger) if x["step"] == "journal_draft"]
    assert line["run_id"] == "journal:ireland-2026/day-20"
    assert (line["model"], line["input_tokens"], line["output_tokens"], line["usd"]) == (
        "none",
        0,
        0,
        0,
    )


def _one_photo(tmp_path):
    from PIL import Image

    photos = tmp_path / "photos"
    photos.mkdir()
    Image.new("RGB", (64, 48), (90, 120, 150)).save(photos / "a.jpg")
    return photos


def test_the_cleanup_gate_sees_no_model_call_on_a_day_built_without_ai(ledger, tmp_path):
    """JP's rule: every journal day gets the AI language cleanup. The kick-off's
    gate reads ``calls`` for the day's run; a day built with --ai none must read
    0, so the gate refuses its preview."""
    from gomoveshift.journal_day import build

    build.run(
        _one_photo(tmp_path), "We walked.", 20, tmp_path / "out", "ireland-2026", backend="none"
    )
    t = spend.totals(run="journal:ireland-2026/day-20")
    assert (t["calls"], t["input_tokens"] + t["output_tokens"], t["not_counted"]) == (0, 0, 0)


def test_the_cleanup_gate_sees_each_claude_call_on_a_cleaned_day(ledger, tmp_path):
    from gomoveshift.journal_day import ai, build

    def runner(cmd, **kw):
        out = {
            "result": "not json",
            "total_cost_usd": 0.002,
            "usage": {"input_tokens": 30, "output_tokens": 3},
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")

    with patch.object(ai, "contact_sheet", return_value=MagicMock()):
        result = build.run(
            _one_photo(tmp_path),
            "We walked.",
            20,
            tmp_path / "out",
            "ireland-2026",
            backend="claude-cli",
            runner=runner,
        )
    assert result.errors  # a reply that never fits saves nothing
    t = spend.totals(run="journal:ireland-2026/day-20")
    assert (t["calls"], t["input_tokens"], t["output_tokens"]) == (2, 60, 6)


def _failing_runner(stdout):
    def runner(cmd, **kw):
        return SimpleNamespace(returncode=1, stdout=stdout, stderr="")

    return runner


def test_a_failed_cleanup_call_says_why_and_records_what_it_used(ledger):
    """Day 19 rehearsal: claude -p exited 1 with an empty stderr. With
    --output-format json the reason is in stdout's envelope, and a failed call can
    still have used tokens."""
    from gomoveshift.journal_day import ai

    envelope = {
        "is_error": True,
        "result": "Claude refused: usage limit reached",
        "total_cost_usd": 0.0007,
        "usage": {"input_tokens": 12, "output_tokens": 0},
    }
    with patch.object(ai, "contact_sheet", return_value=MagicMock()):
        with pytest.raises(RuntimeError, match="usage limit reached"):
            ai.via_cli("notes", [], run=_failing_runner(json.dumps(envelope)))
    (line,) = _lines(ledger)
    assert (line["step"], line["counted"], line["input_tokens"], line["usd"]) == (
        "journal_draft",
        True,
        12,
        0.0007,
    )


def test_a_failed_call_with_no_envelope_is_written_as_not_counted(ledger):
    from gomoveshift.journal_day import ai

    with patch.object(ai, "contact_sheet", return_value=MagicMock()):
        with pytest.raises(RuntimeError, match="claude -p failed"):
            ai.via_cli("notes", [], run=_failing_runner(""))
    (line,) = _lines(ledger)
    assert (line["step"], line["counted"]) == ("journal_draft", False)
