"""Antigravity runs on plan quota: before any model call Framegrade proves, with the free
agy commands only, that the run cannot be charged and that quota is left."""

import json
import subprocess
from types import SimpleNamespace

import pytest

from gomoveshift import llm_cli, llm_guard, spend
from gomoveshift.cli.handlers import journal_day as jd
from gomoveshift.cli.parser import _build_parser

LOCK = '{"useG1Credits":false,"permissions":{"deny":["command(*)"]}}'
MODEL = "gemini-4-hydrogen-high"
KEYS = ["writer", "ready", "reason", "retry_at", "version", "model", "quota", "credits"]


def _config(**over):
    cfg = {"useG1Credits": False, "gcp": None, "modelProvider": ""}
    cfg.update(over)
    return {"command": {"name": "config", "data": {"config": cfg}}}


def _usage(five=0.95, week=0.99):
    buckets = [
        {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": week,
         "reset_time": "2026-12-18T16:57:22Z"},
        {"id": "gemini-5h", "window": "5h", "remaining_fraction": five,
         "reset_time": "2026-12-12T13:19:41Z"},
    ]  # fmt: skip
    return {"command": {"name": "usage", "data": {"groups": [{"name": "G", "buckets": buckets}]}}}


def _credits(n=0):
    return {"command": {"name": "credits", "data": {"remaining_credits": n}}}


class Fake:
    """A stand-in for subprocess.run: answers each free agy command, records argv."""

    def __init__(self, config=None, usage=None, credits=None, models=None, raw=None):
        self.calls = []
        self.replies = {
            "/config": _config() if config is None else config,
            "/usage": _usage() if usage is None else usage,
            "/credits": _credits() if credits is None else credits,
        }
        self.models = (
            f"Fetching available models...\n{MODEL}\tGemini 4 Hydrogen (High)\n"
            if models is None
            else models
        )
        self.raw = raw or {}  # command -> (text, rc), or an exception to raise

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw))
        key = next((a for a in argv if a.startswith("/")), argv[1] if len(argv) > 1 else "")
        if key in self.raw:
            got = self.raw[key]
            if isinstance(got, BaseException):
                raise got
            out, rc = got
            return subprocess.CompletedProcess(argv, rc, out, "")
        if key == "models":
            return subprocess.CompletedProcess(argv, 0, self.models, "")
        if key == "--version":
            return subprocess.CompletedProcess(argv, 0, "1.5.30\n", "")
        return subprocess.CompletedProcess(argv, 0, json.dumps(self.replies[key]), "")


def _check(fake, env=None):
    return llm_guard.check("antigravity", run=fake, env=env or {})


def test_ready_case_reports_everything():
    r = _check(Fake())
    assert r["ready"] is True and r["retry_at"] is None
    assert list(r) == KEYS
    assert r["writer"] == "antigravity" and r["version"] == "1.5.30" and r["model"] == MODEL
    assert r["credits"] == 0
    assert {q["window"] for q in r["quota"]} == {"5h", "weekly"}
    assert r["quota"][0].keys() == {"window", "remaining", "reset"}


def test_free_commands_only_with_the_lock_and_no_stdin():
    fake = Fake()
    _check(fake)
    slash = [c for c, _ in fake.calls if any(a.startswith("/") for a in c)]
    assert {a for c in slash for a in c if a.startswith("/")} == {"/config", "/usage", "/credits"}
    for argv in slash:
        assert argv[argv.index("--settings") + 1] == LOCK
        assert "--output-format" in argv and "json" in argv
    for _, kw in fake.calls:
        assert kw["stdin"] == subprocess.DEVNULL and kw["timeout"] > 0
    flat = " ".join(" ".join(c) for c, _ in fake.calls)
    assert '"useG1Credits":true' not in flat and "dangerously" not in flat


@pytest.mark.parametrize(
    "fake, word",
    [
        (Fake(config=_config(useG1Credits=True)), "useG1Credits"),
        (Fake(config=_config(gcp={"project": "p"})), "gcp"),
        (Fake(config=_config(modelProvider="vertex")), "modelProvider"),
        (Fake(models="other-model\tX\n"), MODEL),
    ],
)
def test_each_cost_refusal(fake, word):
    r = _check(fake)
    assert r["ready"] is False and word in r["reason"]


def test_a_bucket_under_the_floor_refuses_with_the_latest_reset():
    r = _check(Fake(usage=_usage(five=0.05, week=0.04)))
    assert r["ready"] is False and "5h" in r["reason"]
    assert r["retry_at"] == "2026-12-18T16:57:22Z"  # the latest of the buckets under the floor
    r = _check(Fake(usage=_usage(five=0.05)))
    assert r["retry_at"] == "2026-12-12T13:19:41Z"


def test_floor_is_an_env_setting():
    fake = Fake(usage=_usage(five=0.15))
    assert _check(fake)["ready"] is True
    assert _check(fake, {"GMS_AGY_QUOTA_FLOOR": "0.20"})["ready"] is False
    assert _check(fake, {"GMS_AGY_QUOTA_FLOOR": "junk"})["ready"] is False


def test_pinned_model_is_an_env_setting():
    r = _check(Fake(models="m-two\tM\n"), {"GMS_AGY_MODEL": "m-two"})
    assert r["ready"] is True and r["model"] == "m-two"


@pytest.mark.parametrize(
    "fake",
    [
        Fake(config={"command": {"data": {}}}),  # a missing key
        Fake(config=_config(useG1Credits="no")),  # a wrong type
        Fake(usage={"command": {"data": {"groups": []}}}),  # no buckets at all
        Fake(usage={"command": {"data": {"groups": [{"buckets": [{"id": "x"}]}]}}}),
        Fake(credits={"command": {"data": {"remaining_credits": "0"}}}),
        Fake(raw={"/usage": ("not json", 0)}),  # non-JSON
        Fake(raw={"/config": ("{}", 1)}),  # a non-zero exit
        Fake(raw={"/credits": subprocess.TimeoutExpired("agy", 30)}),  # a timeout
        Fake(raw={"/usage": FileNotFoundError("agy")}),
    ],
)
def test_unknown_shapes_are_never_fine(fake):
    r = _check(fake)
    assert r["ready"] is False and r["reason"]


def test_other_writers_have_no_check():
    fake = Fake()
    r = llm_guard.check("claude", run=fake, env={})
    assert r["ready"] is True and r["reason"] == "no check for this writer" and not fake.calls
    assert list(r) == KEYS


# -- llm-check ---------------------------------------------------------------------------


def _cli(monkeypatch, result, argv=("llm-check", "antigravity", "--json")):
    monkeypatch.setattr(llm_guard, "check", lambda writer, **k: result)
    args = _build_parser().parse_args(list(argv))
    from gomoveshift.cli.handlers.llm_check import cmd_llm_check

    return cmd_llm_check(args)


def test_llm_check_prints_one_json_line_and_exits_0_or_76(monkeypatch, capsys):
    ok = llm_guard.check("claude", run=Fake(), env={})
    bad = _check(Fake(config=_config(useG1Credits=True)))  # before _cli patches check
    assert _cli(monkeypatch, ok) == 0
    (line,) = capsys.readouterr().out.splitlines()
    assert list(json.loads(line)) == KEYS
    assert _cli(monkeypatch, bad) == 76 == llm_guard.EXIT_WRITER_WAIT
    (line,) = capsys.readouterr().out.splitlines()
    assert json.loads(line)["ready"] is False


# -- journal-day -------------------------------------------------------------------------

NOT_READY = {
    "writer": "antigravity", "ready": False, "reason": "quota 5h 5% left", "retry_at": "T",
    "version": "1", "model": MODEL, "quota": [], "credits": 0,
}  # fmt: skip


def _jd_args(*argv):
    return _build_parser().parse_args(
        ["journal-day", "p", "--notes", "n.txt", "--day", "12", *argv]
    )


class ReachedError(Exception):
    pass


@pytest.fixture
def jd_env(monkeypatch):
    monkeypatch.delenv("GMS_LLM", raising=False)
    monkeypatch.setattr(llm_cli.shutil, "which", lambda c: "/bin/" + c)

    def boom(args):
        raise ReachedError

    monkeypatch.setattr(jd, "_photos_from_drive", boom)  # the first step after the gates
    calls = []
    monkeypatch.setattr(llm_guard, "check", lambda w, **k: calls.append(w) or NOT_READY)
    return calls


@pytest.mark.parametrize(
    "argv, env",
    [
        (("--llm", "research=antigravity"), None),
        (("--llm", "draft=antigravity"), None),
        ((), "draft=antigravity"),
    ],
)
def test_journal_day_refuses_with_76_before_any_model_call(jd_env, monkeypatch, capsys, argv, env):
    if env:
        monkeypatch.setenv("GMS_LLM", env)
    assert jd.cmd_journal_day(_jd_args(*argv)) == 76
    err = capsys.readouterr().err.strip().splitlines()[-1]
    assert json.loads(err) == NOT_READY
    assert jd_env == ["antigravity"]


def test_journal_day_runs_no_check_without_antigravity(jd_env):
    with pytest.raises(ReachedError):
        jd.cmd_journal_day(_jd_args("--llm", "draft=gemini"))
    with pytest.raises(ReachedError):
        jd.cmd_journal_day(_jd_args())
    assert jd_env == []


def test_journal_day_passes_when_ready(jd_env, monkeypatch):
    monkeypatch.setattr(llm_guard, "check", lambda w, **k: {**NOT_READY, "ready": True})
    with pytest.raises(ReachedError):
        jd.cmd_journal_day(_jd_args("--llm", "draft=antigravity"))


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
    with spend.run_scope("journal:t/day-1"), spend.check_passed():
        spend.record_usage("journal_draft", MODEL, AGY)
    spend.record_usage("other", "sonnet", {"output_tokens": 1})
    assert spend.void_run("journal:t/day-1", "credits changed 0 -> 3") == 1
    first, other = _lines(ledger)
    assert first["counted"] is False and "credits changed" in first["why"] and "usd" not in first
    assert other["counted"] is True
    t = spend.totals(run="journal:t/day-1")
    assert t["not_counted"] == 1 and t["calls"] == 0


def test_journal_day_reports_an_error_when_credits_changed(ledger, monkeypatch, capsys):
    monkeypatch.setattr(llm_guard, "read_credits", lambda **k: (3, ""))
    args = SimpleNamespace(agy_credits=0, trip="t", day=1)
    with spend.run_scope("journal:t/day-1"), spend.check_passed():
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
