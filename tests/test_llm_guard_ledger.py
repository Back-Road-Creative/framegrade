"""The spend-ledger side of the Antigravity guard: a passed check prices the run's calls
at $0, and a changed credits balance voids that run's lines."""

import json
from types import SimpleNamespace

import pytest

from gomoveshift import llm_cli, llm_guard, spend
from gomoveshift.cli.handlers import journal_day as jd
from gomoveshift.cli.parser import _build_parser
from tests.test_llm_guard import MODEL, NOT_READY, ReachedError

# -- ledger ------------------------------------------------------------------------------


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "spend.jsonl"
    monkeypatch.setenv("GMS_SPEND_LEDGER", str(path))
    monkeypatch.setenv("GMS_RUN_ID", "run-1")
    return path


def _lines(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


AGY = {"input_tokens": 100, "output_tokens": 20, "plan": "antigravity"}


def test_usd_zero_only_with_a_passed_check(ledger):
    spend.record_usage("journal_draft", MODEL, AGY)
    with spend.check_passed():
        spend.record_usage("journal_draft", MODEL, AGY)
    spend.record_usage("journal_draft", MODEL, AGY)  # the flag is scoped to the run
    a, b, c = _lines(ledger)
    assert a["usd"] is None and b["usd"] == 0 and c["usd"] is None
    assert b["plan"] == "antigravity"
    assert spend.totals(run="run-1")["unpriced"] == 2


def test_claude_usage_is_priced_as_before_even_inside_a_passed_check(ledger):
    with spend.check_passed():
        spend.record_usage("s", "sonnet", {"output_tokens": 1, "usd": 0.5})
        spend.record_usage("s", "sonnet", {"output_tokens": 1})
    assert [x["usd"] for x in _lines(ledger)] == [0.5, None]


def test_a_credits_change_voids_the_runs_lines(ledger):
    with spend.run_scope("journal:t/day-1"), spend.check_passed() as cid:
        spend.record_usage("journal_draft", MODEL, AGY)
    spend.record_usage("other", "sonnet", {"output_tokens": 1})
    assert spend.void_run("journal:t/day-1", "credits changed 0 -> 3", check=cid) == 1
    first, other = _lines(ledger)
    assert first["counted"] is False and "credits changed" in first["why"] and "usd" not in first
    assert other["counted"] is True
    t = spend.totals(run="journal:t/day-1")
    assert t["not_counted"] == 1 and t["calls"] == 0


def test_journal_day_reports_an_error_when_credits_changed(ledger, monkeypatch, capsys):
    monkeypatch.setattr(llm_guard, "read_credits", lambda **k: (3, ""))
    args = SimpleNamespace(agy_credits=0, trip="t", day=1, agy_check=None)
    with spend.run_scope("journal:t/day-1"), spend.check_passed() as args.agy_check:
        spend.record_usage("journal_draft", MODEL, AGY)
    assert jd._verify_credits(args) == 1
    assert "credits" in capsys.readouterr().out
    assert _lines(ledger)[0]["counted"] is False
    monkeypatch.setattr(llm_guard, "read_credits", lambda **k: (0, ""))
    assert jd._verify_credits(args) == 0


def test_summary_wording_agy_only_versus_claude(ledger):
    with spend.check_passed():
        spend.record_usage("journal_draft", MODEL, AGY)
    only = spend.summary_line(spend.totals(run="run-1"))
    assert "at no charge (Antigravity plan quota)" in only and "as Claude reports it" not in only
    spend.record_usage("journal_research", "sonnet", {"output_tokens": 5, "usd": 0.01})
    mixed = spend.summary_line(spend.totals(run="run-1"))
    assert "as Claude reports it" in mixed
    claude_only = {"input_tokens": 1, "output_tokens": 1, "calls": 1, "usd": 0.01,
                   "unpriced": 0, "not_counted": 0}  # fmt: skip
    assert spend.summary_line(claude_only).endswith("$0.0100 as Claude reports it")


def test_summary_says_no_charge_only_when_usd_is_zero():
    t = {"input_tokens": 1, "output_tokens": 1, "calls": 1, "plan_calls": 1, "usd": 0.02,
         "unpriced": 0, "not_counted": 0}  # fmt: skip
    assert "no charge" not in spend.summary_line(t)
    assert "no charge" in spend.summary_line({**t, "usd": 0})


def test_unreadable_credits_after_the_run_are_an_error(ledger, monkeypatch, capsys):
    monkeypatch.setattr(llm_guard, "read_credits", lambda **k: (None, "exit 1"))
    args = SimpleNamespace(agy_credits=0, trip="t", day=1, agy_check=None)
    with spend.run_scope("journal:t/day-1"), spend.check_passed() as cid:
        args.agy_check = cid
        spend.record_usage("journal_draft", MODEL, AGY)
    assert jd._verify_credits(args) == 1
    assert "unreadable" in capsys.readouterr().out
    assert _lines(ledger)[0]["counted"] is False


def test_void_touches_only_this_checks_lines(ledger):
    with spend.run_scope("journal:t/day-1"):
        with spend.check_passed() as first:
            spend.record_usage("journal_draft", MODEL, AGY)
        with spend.check_passed() as second:
            spend.record_usage("journal_draft", MODEL, AGY)
    assert first != second
    assert spend.void_run("journal:t/day-1", "credits changed", check=second) == 1
    earlier, later = _lines(ledger)
    assert earlier["usd"] == 0 and earlier.get("counted") is not False
    assert later["counted"] is False and later["check"] == second
    assert spend.void_run("journal:t/day-1", "x", check=None) == 0


def test_void_waits_for_the_lock_and_keeps_a_line_appended_meanwhile(ledger):
    import threading

    with spend.run_scope("journal:t/day-1"), spend.check_passed() as cid:
        spend.record_usage("journal_draft", MODEL, AGY)
    held, release = threading.Event(), threading.Event()

    def holder():
        with spend._locked(ledger):
            held.set()
            release.wait(10)

    h = threading.Thread(target=holder)
    h.start()
    assert held.wait(10)
    done = []
    v = threading.Thread(target=lambda: done.append(spend.void_run("journal:t/day-1", "w", cid)))
    v.start()
    v.join(0.3)
    assert v.is_alive() and not done  # blocked on the lock
    with ledger.open("a", encoding="utf-8") as fh:  # the holder appends during the wait
        fh.write(json.dumps({"step": "later", "run_id": "x"}) + "\n")
    release.set()
    h.join(10)
    v.join(10)
    assert done == [1]
    voided, later = _lines(ledger)
    assert voided["counted"] is False and later["step"] == "later"
    assert [p.name for p in ledger.parent.iterdir() if p.name.endswith(".tmp")] == []


def test_void_keeps_the_ledger_mode(ledger):
    with spend.run_scope("journal:t/day-1"), spend.check_passed() as cid:
        spend.record_usage("journal_draft", MODEL, AGY)
    ledger.chmod(0o664)
    assert spend.void_run("journal:t/day-1", "w", check=cid) == 1
    assert ledger.stat().st_mode & 0o777 == 0o664


def test_an_unopenable_lock_file_never_drops_a_line(ledger, monkeypatch):
    real = type(ledger).open

    def deny_lock(self, *a, **k):
        if self.name.endswith(".lock"):
            raise PermissionError("read-only directory")
        return real(self, *a, **k)

    monkeypatch.setattr(type(ledger), "open", deny_lock)
    spend.record_usage("s", "sonnet", {"output_tokens": 1})
    assert [x["step"] for x in _lines(ledger)] == ["s"]


def test_a_failed_void_is_reported_and_returns_1(ledger, monkeypatch, capsys):
    def boom(*a, **k):
        raise OSError("no lock")

    monkeypatch.setattr(spend, "void_run", boom)
    monkeypatch.setattr(llm_guard, "read_credits", lambda **k: (3, ""))
    args = SimpleNamespace(agy_credits=0, trip="t", day=1, agy_check="abc")
    assert jd._verify_credits(args) == 1
    assert "NOT voided" in capsys.readouterr().out


# -- cmd_journal_day end to end through a stubbed _build ----------------------------------


@pytest.fixture
def jd_run(monkeypatch, tmp_path, ledger):
    """cmd_journal_day past every gate; _build, _report and the site lookups are stubbed."""
    from gomoveshift.journal_day import build, site, transcripts

    monkeypatch.delenv("GMS_LLM", raising=False)
    monkeypatch.setattr(llm_cli.shutil, "which", lambda c: "/bin/" + c)
    monkeypatch.setattr(jd, "_photos_from_drive", lambda a: None)
    monkeypatch.setattr(
        llm_guard, "check", lambda w, **k: {**NOT_READY, "ready": True, "credits": 0}
    )
    monkeypatch.setattr(transcripts, "day_notes", lambda paths: ("notes", []))
    monkeypatch.setattr(jd, "_facts_path", lambda a: None)
    monkeypatch.setattr(jd, "_trip_and_day", lambda s, a: ("t", 12, ""))
    monkeypatch.setattr(site, "journey_base_region", lambda *a: ("", "none"))
    for name in ("_build_options", "_gazetteer_input", "_sights_precheck", "_track_inputs"):
        monkeypatch.setattr(jd, name, lambda *a, **k: None)
    monkeypatch.setattr(jd, "_route_reel_auto", lambda *a, **k: False)
    monkeypatch.setattr(jd, "_report", lambda *a, **k: 0)
    monkeypatch.setattr(build, "journal_use", lambda trip, day: f"journal:{trip}/day-{day}")
    state = {"credits": 0, "reads": 0, "ledger": ledger}

    def fake_read(**k):
        state["reads"] += 1
        return state["credits"], ""

    monkeypatch.setattr(llm_guard, "read_credits", fake_read)
    notes = tmp_path / "n.txt"
    notes.write_text("notes")
    state["args"] = _build_parser().parse_args(
        ["journal-day", "p", "--notes", str(notes), "--day", "12", "--llm", "draft=antigravity",
         "--no-used-ledger"]
    )  # fmt: skip
    return state


def _stub_build(monkeypatch, state, moves_to=None, raises=False):
    seen = []

    def build(*a, **k):
        with spend.run_scope("journal:t/day-12"):
            spend.record_usage("journal_draft", MODEL, AGY)
        seen.append(_lines(state["ledger"])[-1]["usd"])
        if moves_to is not None:
            state["credits"] = moves_to
        if raises:
            raise ReachedError
        return SimpleNamespace(walks=[], errors=[], draft="d")

    monkeypatch.setattr(jd, "_build", build)
    return seen


def test_journal_day_prices_inside_a_check_and_voids_on_a_credits_change(jd_run, monkeypatch):
    seen = _stub_build(monkeypatch, jd_run, moves_to=5)
    assert jd.cmd_journal_day(jd_run["args"]) == 1
    assert seen == [0]  # priced at $0 only inside the check
    assert jd_run["reads"] == 1
    line = _lines(jd_run["ledger"])[0]
    assert line["counted"] is False and "credits changed" in line["why"]


def test_journal_day_unchanged_credits_keeps_the_zero_and_returns_0(jd_run, monkeypatch):
    _stub_build(monkeypatch, jd_run)
    assert jd.cmd_journal_day(jd_run["args"]) == 0
    assert jd_run["reads"] == 1 and _lines(jd_run["ledger"])[0]["usd"] == 0


def test_journal_day_rereads_credits_when_build_raises(jd_run, monkeypatch):
    _stub_build(monkeypatch, jd_run, moves_to=5, raises=True)
    with pytest.raises(ReachedError):
        jd.cmd_journal_day(jd_run["args"])
    assert jd_run["reads"] == 1
    assert _lines(jd_run["ledger"])[0]["counted"] is False


def test_journal_day_without_antigravity_reads_no_credits(jd_run, monkeypatch):
    jd_run["args"].llm = []
    _stub_build(monkeypatch, jd_run)
    assert jd.cmd_journal_day(jd_run["args"]) == 0
    assert jd_run["reads"] == 0 and _lines(jd_run["ledger"])[0]["usd"] is None


def test_a_failed_void_does_not_replace_the_builds_exception(jd_run, monkeypatch):
    _stub_build(monkeypatch, jd_run, moves_to=5, raises=True)

    def boom(*a, **k):
        raise OSError("no lock")

    monkeypatch.setattr(spend, "void_run", boom)
    with pytest.raises(ReachedError):
        jd.cmd_journal_day(jd_run["args"])


def test_spend_imports_without_fcntl():
    """Windows has no fcntl; the ledger lock goes through pipeline._file_lock."""
    import subprocess
    import sys

    code = "import sys; sys.modules['fcntl'] = None; import gomoveshift.spend"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
