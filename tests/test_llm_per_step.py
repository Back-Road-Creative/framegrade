"""Each model step can run on Claude, Gemini or ChatGPT; every call lands in the ledger."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from gomoveshift import llm_cli, spend
from gomoveshift.cli.handlers import journal_day as jd
from gomoveshift.cli.parser import _build_parser
from gomoveshift.journal_day import ai, research

GEMINI_OUT = json.dumps(
    {
        "response": '{"sentences": [{"old": "We went.", "new": "We walked."}]}',
        "stats": {
            "models": {
                "gemini-2.5-pro": {"tokens": {"prompt": 120, "candidates": 30, "total": 150}}
            }
        },
    }
)
CODEX_OUT = "\n".join(
    json.dumps(e)
    for e in (
        {"type": "thread.started", "thread_id": "t1"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": '{"facts": []}'}},
        {"type": "turn.completed", "usage": {"input_tokens": 200, "output_tokens": 40}},
    )
)


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "spend.jsonl"
    monkeypatch.setenv(spend.LEDGER_ENV, str(path))
    monkeypatch.delenv("GMS_LLM", raising=False)
    return path


def _fake(stdout, code=0):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=code, stdout=stdout, stderr="")

    run.calls = calls
    return run


# -- selection ---------------------------------------------------------------------------


def test_every_step_is_claude_by_default():
    assert llm_cli.resolve([], {}) == {
        "research": "claude",
        "draft": "claude",
        "captions": "claude",
    }


def test_env_is_honoured_and_the_flag_wins():
    env = {"GMS_LLM": "draft=gemini, captions=chatgpt"}
    assert llm_cli.resolve([], env) == {
        "research": "claude",
        "draft": "gemini",
        "captions": "chatgpt",
    }
    assert llm_cli.resolve(["draft=claude"], env)["draft"] == "claude"


@pytest.mark.parametrize("bad", ["draft=grok", "title=gemini", "draft", "=gemini"])
def test_unknown_step_or_provider_is_refused(bad):
    with pytest.raises(ValueError, match="draft|title|STEP=PROVIDER|grok"):
        llm_cli.resolve([bad], {})


def test_a_missing_cli_names_step_provider_and_command():
    sel = llm_cli.resolve(["draft=chatgpt"], {})
    with pytest.raises(RuntimeError) as exc:
        llm_cli.require(sel, ["research", "draft"], which=lambda c: None)
    assert "draft" in str(exc.value) and "chatgpt" in str(exc.value) and "codex" in str(exc.value)


# -- argv and the ledger -----------------------------------------------------------------


def test_default_research_argv_is_unchanged(ledger):
    run = _fake(json.dumps({"result": json.dumps({"facts": []})}))
    research.research("n", [], [], run=run)
    cmd = run.calls[0]
    assert cmd[0] == "claude" and cmd[1] == "-p" and cmd[3:5] == ["--model", "sonnet"]
    assert "--allowedTools" in cmd and "WebSearch,WebFetch" in cmd


def test_gemini_draft_step_uses_its_cli_and_records_tokens(ledger):
    run = _fake(GEMINI_OUT)
    out = ai.rewrite_sentences(
        ["We went."], "notes", backend="claude-cli", run=run, provider="gemini"
    )
    assert out == {"We went.": "We walked."}
    cmd = run.calls[0]
    assert cmd[0] == "gemini" and "-p" in cmd and cmd[cmd.index("--output-format") + 1] == "json"
    (line,) = spend.read(ledger)
    assert (line["step"], line["model"], line["counted"]) == (
        "journal_draft",
        "gemini-2.5-pro",
        True,
    )
    assert (line["input_tokens"], line["output_tokens"]) == (120, 30)


def test_chatgpt_research_step_uses_codex_and_records_tokens(ledger):
    run = _fake(CODEX_OUT)
    assert research.research("n", [], [], run=run, provider="chatgpt") == []
    cmd = run.calls[0]
    assert cmd[0] == "codex" and "exec" in cmd and "--json" in cmd
    (line,) = spend.read(ledger)
    assert line["step"] == "journal_research" and line["counted"] is True
    assert (line["input_tokens"], line["output_tokens"]) == (200, 40)


def test_unparseable_counts_is_not_counted_never_estimated(ledger):
    run = _fake(json.dumps({"response": "hello"}))
    reply = llm_cli.run_prompt("journal_draft", "p", "gemini", run=run)
    assert reply.text == "hello"
    (line,) = spend.read(ledger)
    assert line["counted"] is False and "gemini reported no token counts" in line["why"]
    assert "input_tokens" not in line


def test_garbage_output_is_not_counted_and_raises(ledger):
    with pytest.raises(RuntimeError, match="gemini"):
        llm_cli.run_prompt("journal_draft", "p", "gemini", run=_fake("not json at all", code=1))
    (line,) = spend.read(ledger)
    assert line["counted"] is False


def test_a_cli_reply_that_is_not_text_is_refused(ledger):
    with pytest.raises(RuntimeError):
        llm_cli.run_prompt("journal_draft", "p", "chatgpt", run=_fake('{"type":"thread.started"}'))
    assert spend.read(ledger)[0]["counted"] is False


# -- the gate before any work ------------------------------------------------------------


class ReachedError(Exception):
    pass


def _args(*argv):
    return _build_parser().parse_args(
        ["journal-day", "p", "--notes", "n.txt", "--day", "12", *argv]
    )


@pytest.fixture
def work(monkeypatch):
    """Any photo or model work reaching here raises ReachedError."""

    def boom(*a, **k):
        raise ReachedError

    monkeypatch.setattr(jd, "_photos_from_drive", boom)
    monkeypatch.delenv("GMS_LLM", raising=False)


def test_refused_before_any_work_when_the_cli_is_missing(work, monkeypatch, capsys):
    monkeypatch.setattr(llm_cli.shutil, "which", lambda c: None)
    assert jd.cmd_journal_day(_args("--llm", "draft=gemini")) == 2
    msg = capsys.readouterr().out
    assert "draft" in msg and "gemini" in msg and "not on PATH" in msg


def test_refused_before_any_work_for_an_unknown_provider(work, capsys):
    assert jd.cmd_journal_day(_args("--llm", "draft=grok")) == 2
    assert "grok" in capsys.readouterr().out


def test_env_alone_triggers_the_gate_and_the_flag_overrides_it(work, monkeypatch, capsys):
    monkeypatch.setattr(llm_cli.shutil, "which", lambda c: None)
    monkeypatch.setenv("GMS_LLM", "research=chatgpt")
    assert jd.cmd_journal_day(_args()) == 2
    assert "codex" in capsys.readouterr().out
    with pytest.raises(ReachedError):  # the flag put research back on claude: the gate passes
        jd.cmd_journal_day(_args("--llm", "research=claude"))


def test_default_claude_passes_the_gate_without_looking_for_a_cli(work, monkeypatch):
    monkeypatch.setattr(llm_cli.shutil, "which", lambda c: None)
    with pytest.raises(ReachedError):
        jd.cmd_journal_day(_args())


# -- photo captions ----------------------------------------------------------------------


def test_captions_follow_gms_llm(tmp_path, monkeypatch):
    from gomoveshift.pipeline.photos.caption_generator import CaptionGenerator

    seen = []
    monkeypatch.setattr(
        llm_cli,
        "run_prompt",
        lambda step, prompt, provider, **kw: (
            seen.append((step, provider)) or llm_cli.Reply("[]", None, "m")
        ),
    )
    gen = CaptionGenerator(caption_dir=tmp_path)
    monkeypatch.setenv("GMS_LLM", "captions=gemini")
    assert gen._call_llm("p") == "[]"
    assert seen == [("photo_captions", "gemini")]


def test_captions_refuse_before_selection_when_the_cli_is_missing(tmp_path, monkeypatch):
    from gomoveshift.pipeline.photos.caption_generator import CaptionGenerator

    monkeypatch.setattr(llm_cli.shutil, "which", lambda c: None)
    monkeypatch.setenv("GMS_LLM", "captions=chatgpt")
    with pytest.raises(RuntimeError, match="captions=chatgpt.*codex"):
        CaptionGenerator(caption_dir=tmp_path).ensure_week_unwritten("2026-12-07")


# -- gaps: --ai api, the captions flag, fail-closed parsers ------------------------------


def test_ai_api_with_a_non_claude_draft_is_refused_before_any_work(work, capsys):
    assert jd.cmd_journal_day(_args("--ai", "api", "--llm", "draft=gemini")) == 2
    msg = capsys.readouterr().out
    assert "--ai api" in msg and "draft=gemini" in msg and "claude-cli" in msg


def test_ai_api_with_a_non_claude_draft_from_env_is_refused(work, monkeypatch, capsys):
    monkeypatch.setenv("GMS_LLM", "draft=chatgpt")
    assert jd.cmd_journal_day(_args("--ai", "api")) == 2
    assert "--ai api" in capsys.readouterr().out


def test_ai_api_default_and_research_choice_still_pass(work, monkeypatch):
    monkeypatch.setattr(llm_cli.shutil, "which", lambda c: "/bin/x")
    with pytest.raises(ReachedError):
        jd.cmd_journal_day(_args("--ai", "api"))
    with pytest.raises(ReachedError):  # research always runs through a CLI, even in api mode
        jd.cmd_journal_day(_args("--ai", "api", "--llm", "research=gemini"))


def test_journal_day_refuses_a_captions_flag(work, capsys):
    assert jd.cmd_journal_day(_args("--llm", "captions=gemini")) == 2
    assert "photos generate --llm" in capsys.readouterr().out


def test_photos_generate_llm_flag_picks_the_captions_provider(tmp_path, monkeypatch):
    from gomoveshift.pipeline.photos.caption_generator import CaptionGenerator

    args = _build_parser().parse_args(["photos", "generate", "--llm", "captions=gemini"])
    assert args.llm == ["captions=gemini"]
    seen = []
    monkeypatch.setattr(
        llm_cli,
        "run_prompt",
        lambda step, prompt, provider, **kw: (
            seen.append(provider) or llm_cli.Reply("[]", None, "m")
        ),
    )
    gen = CaptionGenerator(caption_dir=tmp_path)
    gen.llm_flags = args.llm
    monkeypatch.setenv("GMS_LLM", "captions=chatgpt")  # the flag wins over the env
    gen._call_llm("p")
    monkeypatch.delenv("GMS_LLM")
    gen.llm_flags = []
    monkeypatch.setenv("GMS_LLM", "captions=chatgpt")  # env is the fallback
    gen._call_llm("p")
    assert seen == ["gemini", "chatgpt"]


@pytest.mark.parametrize(
    ("provider", "out", "needle"),
    [
        ("gemini", "plain text, not json", "gemini"),
        ("gemini", json.dumps({"stats": {}}), "gemini"),
        ("gemini", json.dumps({"response": 5}), "gemini"),
        ("chatgpt", '{"type":"thread.started"}\n{"type":"turn.completed"}', "chatgpt"),
        ("chatgpt", "not json", "chatgpt"),
    ],
)
def test_unrecognised_shape_raises_naming_the_provider(ledger, provider, out, needle):
    with pytest.raises(RuntimeError, match=needle):
        llm_cli.run_prompt("journal_draft", "p", provider, run=_fake(out))
    (line,) = spend.read(ledger)
    assert line["counted"] is False and "input_tokens" not in line


def test_gemini_partial_tokens_are_unknown_not_zero(ledger):
    out = json.dumps({"response": "hi", "stats": {"models": {"m": {"tokens": {"prompt": 9}}}}})
    reply = llm_cli.run_prompt("journal_draft", "p", "gemini", run=_fake(out))
    assert reply.text == "hi" and reply.usage is None
    (line,) = spend.read(ledger)
    assert line["counted"] is False


def test_codex_turn_without_output_tokens_is_unknown_not_zero(ledger):
    out = "\n".join(
        json.dumps(e)
        for e in (
            {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
            {"type": "turn.completed", "usage": {"input_tokens": 5}},
        )
    )
    reply = llm_cli.run_prompt("journal_draft", "p", "chatgpt", run=_fake(out))
    assert reply.text == "ok" and reply.usage is None
    assert spend.read(ledger)[0]["counted"] is False


def test_gemini_thoughts_count_as_output_and_a_good_shape_still_counts(ledger):
    out = json.dumps(
        {
            "response": "hi",
            "stats": {"models": {"m": {"tokens": {"prompt": 10, "candidates": 3, "thoughts": 4}}}},
        }
    )
    reply = llm_cli.run_prompt("journal_draft", "p", "gemini", run=_fake(out))
    assert reply.usage == {"input_tokens": 10, "output_tokens": 7}


def test_a_failing_cli_reports_its_stderr_not_the_shape(ledger):
    run = lambda cmd, **kw: SimpleNamespace(returncode=1, stdout="", stderr="not signed in")  # noqa: E731
    with pytest.raises(RuntimeError, match="not signed in"):
        llm_cli.run_prompt("journal_draft", "p", "gemini", run=run)


# -- antigravity -------------------------------------------------------------------------

AGY_OUT = json.dumps(  # agy 1.1.12 --print --output-format json, probed 2026-12-11
    {
        "conversation_id": "c1",
        "status": "SUCCESS",
        "response": '{"facts": []}\n',
        "num_turns": 1,
        "usage": {"input_tokens": 13134, "output_tokens": 88, "thinking_tokens": 738},
    }
)


def test_antigravity_reads_the_photos_read_only_and_records_tokens(ledger, tmp_path):
    sheet = tmp_path / "sheet.jpg"
    run = _fake(AGY_OUT)
    reply = llm_cli.run_prompt("journal_draft", "p", "antigravity", run=run, images=[sheet])
    assert reply.text == '{"facts": []}'
    cmd = run.calls[0]
    assert cmd[:2] == ["agy", "--print"] and cmd[cmd.index("--output-format") + 1] == "json"
    # Plan mode made agy answer with a plan and questions; the lock is in --settings instead.
    assert "--mode" not in cmd and "--settings" in cmd
    assert cmd[cmd.index("--add-dir") + 1] == str(tmp_path) and str(sheet) in cmd[2]
    (line,) = spend.read(ledger)
    assert (line["input_tokens"], line["output_tokens"]) == (13134, 88 + 738)


def test_an_antigravity_error_status_is_refused_never_read_as_empty(ledger):
    out = json.dumps({"status": "ERROR", "response": "", "error": "terminated", "usage": {}})
    with pytest.raises(RuntimeError, match="terminated"):
        llm_cli.run_prompt("journal_draft", "p", "antigravity", run=_fake(out, code=1))
