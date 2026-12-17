"""Antigravity (agy) calls: answer format, no plan mode, a cost lock, a clean conversation list."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from gomoveshift import llm_cli, spend
from PIL import Image

from gomoveshift.journal_day import ai, research
from gomoveshift.journal_day import photos as ph

AGY_OUT = json.dumps(
    {
        "conversation_id": "conv-123",
        "status": "SUCCESS",
        "response": '{"facts": []}\n',
        "usage": {"input_tokens": 100, "output_tokens": 20, "thinking_tokens": 5},
    }
)
PAID = {
    "GEMINI_API_KEY": "k",
    "GOOGLE_API_KEY": "k",
    "GOOGLE_GENAI_USE_VERTEXAI": "true",
    "GOOGLE_GENAI_FOO": "x",
    "AGY_ADC_AUTH": "1",
    "GOOGLE_APPLICATION_CREDENTIALS": "/x.json",
    "GOOGLE_CLOUD_PROJECT": "p",
    "CLOUDSDK_CORE_PROJECT": "p",
    "CLOUDSDK_AUTH_X": "y",
}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setenv(spend.LEDGER_ENV, str(tmp_path / "spend.jsonl"))
    monkeypatch.delenv("GMS_AGY_MODEL", raising=False)
    return tmp_path / "spend.jsonl"


def _fake(stdout=AGY_OUT, clean_rc=0, clean_raises=False):
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw))
        if cmd[:3] == ["agy", "conversations", "clean"]:
            if clean_raises:
                raise subprocess.TimeoutExpired(cmd, 1)
            return SimpleNamespace(returncode=clean_rc, stdout="", stderr="no")
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    run.calls = calls
    return run


def _settings(cmd):
    return json.loads(cmd[cmd.index("--settings") + 1])


def _call(run, **kw):
    return llm_cli.run_prompt("journal_draft", "p", "antigravity", run=run, **kw)


def _main(run):
    return run.calls[0]


def test_no_mode_flag_and_the_settings_lock_is_always_there(ledger):
    for web in (True, False):
        run = _fake()
        _call(run, web=web)
        cmd, _ = _main(run)
        assert "--mode" not in cmd
        s = _settings(cmd)
        assert s["useG1Credits"] is False
        assert "command(*)" in s["permissions"]["deny"]
    assert "--dangerously-skip-permissions" not in cmd


def test_model_is_pinned_and_overridable(ledger, monkeypatch):
    run = _fake()
    _call(run)
    cmd, _ = _main(run)
    assert cmd[cmd.index("--model") + 1] == "gemini-4-hydrogen-high"
    monkeypatch.setenv("GMS_AGY_MODEL", "other-model")
    run = _fake()
    _call(run)
    assert _main(run)[0][_main(run)[0].index("--model") + 1] == "other-model"


def test_schema_and_print_timeout_and_image_dirs(ledger, tmp_path):
    schema = {"type": "object"}
    sheet = tmp_path / "sheet.jpg"
    run = _fake()
    _call(run, schema=schema, images=[sheet], timeout=600)
    cmd, _ = _main(run)
    assert json.loads(cmd[cmd.index("--json-schema") + 1]) == schema
    assert cmd[cmd.index("--print-timeout") + 1] == "570s"
    assert cmd[cmd.index("--add-dir") + 1] == str(tmp_path)
    run = _fake()
    _call(run)
    cmd, _ = _main(run)
    assert "--json-schema" not in cmd and "--add-dir" not in cmd


def test_stdin_is_closed_and_the_paid_env_is_stripped(ledger, monkeypatch):
    for k, v in {**PAID, "KEEP_ME": "yes"}.items():
        monkeypatch.setenv(k, v)
    run = _fake()
    _call(run)
    _, kw = _main(run)
    assert kw["stdin"] is subprocess.DEVNULL
    assert kw["env"]["KEEP_ME"] == "yes"
    assert not set(PAID) & set(kw["env"])


def test_the_env_strip_lives_in_the_builder_for_every_call_kind(ledger, monkeypatch):
    for k, v in PAID.items():
        monkeypatch.setenv(k, v)
    env = llm_cli.agy_env()
    assert not set(PAID) & set(env)


def test_other_writers_are_unchanged(ledger, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    for provider, out in (
        ("claude", json.dumps({"result": "x", "usage": {"input_tokens": 1, "output_tokens": 1}})),
    ):
        run = _fake(out)
        llm_cli.run_prompt("journal_draft", "p", provider, run=run, schema={"a": 1})
        cmd, kw = run.calls[0]
        assert "--json-schema" not in cmd and "--model" not in cmd
        assert "env" not in kw and "stdin" not in kw


def test_the_deny_list_is_the_same_with_the_web_on_or_off(ledger):
    # No permissions rule form blocks agy's search_web (13 forms tried live), so the
    # settings never pretend to: web on or off, the deny list is the shell lock only.
    on, off = _fake(), _fake()
    _call(on, web=True)
    _call(off, web=False)
    assert _settings(_main(on)[0]) == _settings(_main(off)[0])
    assert _settings(_main(on)[0])["permissions"]["deny"] == ["command(*)"]


def test_the_conversation_is_removed_with_the_flag_before_the_id(ledger):
    run = _fake()
    _call(run)
    cmd, _ = run.calls[1]
    # agy parses flags only before the id: `clean <id> -y` fails with 'conversation "-y"'
    assert cmd == ["agy", "conversations", "clean", "-y", "conv-123"]


def test_usage_has_the_plan_and_the_pinned_model(ledger):
    reply = _call(_fake())
    assert reply.model == "gemini-4-hydrogen-high"
    assert reply.usage["plan"] == "antigravity"
    assert (reply.usage["input_tokens"], reply.usage["output_tokens"]) == (100, 25)


@pytest.mark.parametrize("kwargs", [{"clean_rc": 1}, {"clean_raises": True}])
def test_a_cleanup_failure_is_a_warning_never_a_failed_call(ledger, caplog, kwargs):
    run = _fake(**kwargs)
    reply = _call(run)
    assert reply.text == '{"facts": []}'
    assert any("conversation" in r.message for r in caplog.records)


# -- callers ----------------------------------------------------------------------------


def _agy_run(text):
    out = json.dumps({"conversation_id": "c", "status": "SUCCESS", "response": text, "usage": {}})
    return _fake(out)


def _schema_of(run):
    cmd = run.calls[0][0]
    return json.loads(cmd[cmd.index("--json-schema") + 1]), cmd


def test_research_sends_its_format_with_web_on_and_the_full_time_limit(ledger):
    run = _agy_run('{"facts": []}')
    research.research("notes", [], [], run=run, provider="antigravity")
    schema, cmd = _schema_of(run)
    assert schema == research._SCHEMA
    assert _settings(cmd)["permissions"]["deny"] == ["command(*)"]
    # 15 min like the other writers: 4m30s cut a live run off mid-answer (2026-12-12)
    assert cmd[cmd.index("--print-timeout") + 1] == "870s"


def test_the_draft_sends_the_draft_format(ledger, tmp_path):
    path = tmp_path / "IMG_0.jpg"
    Image.new("RGB", (80, 60), (10, 90, 160)).save(path, "JPEG")
    cands = [ph.Photo(path=path, width=80, height=60)]
    run = _agy_run("{}")
    ai._cli_once("n", cands, "", None, run, "claude", "", provider="antigravity")
    schema, _ = _schema_of(run)
    assert schema == ai.SCHEMA


def test_the_rewrite_sends_the_sentences_format_not_the_draft_one(ledger):
    run = _agy_run('{"sentences": [{"old": "a.", "new": "b."}]}')
    got = ai.rewrite_sentences(["a."], "notes", backend="cli", run=run, provider="antigravity")
    assert got == {"a.": "b."}
    schema, _ = _schema_of(run)
    assert schema == ai.SENTENCES_SCHEMA and schema != ai.SCHEMA
    assert set(schema["properties"]) == {"sentences"}


def test_search_redirect_sources_are_dropped():
    good = {"text": "a", "source_url": "https://en.wikipedia.org/wiki/X", "kind": "context"}
    redirect = {
        "text": "b",
        "source_url": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc",
        "kind": "context",
    }
    facts = research.parse(json.dumps({"facts": [good, redirect]}))
    assert [f.text for f in facts] == ["a"]


# -- fixup: cleanup scope, timeout floor, env, redirects, rewrite shape -------------------


@pytest.mark.parametrize(
    "stdout",
    [
        json.dumps({"status": "SUCCESS", "response": "x", "usage": {}}),
        json.dumps({"conversation_id": "", "status": "SUCCESS", "response": "x", "usage": {}}),
        json.dumps({"conversation_id": "  ", "status": "SUCCESS", "response": "x", "usage": {}}),
        json.dumps({"conversation_id": None, "status": "SUCCESS", "response": "x", "usage": {}}),
        json.dumps({"conversation_id": 123, "status": "SUCCESS", "response": "x", "usage": {}}),
        "this is not json",
    ],
)
def test_no_usable_id_means_no_clean(ledger, stdout):
    run = _fake(stdout)
    try:
        _call(run)
    except RuntimeError:
        pass  # a non-JSON reply fails the call; the point is what ran
    assert len(run.calls) == 1
    assert run.calls[0][0][:3] != ["agy", "conversations", "clean"]


def test_the_clean_call_gets_the_stripped_env_and_closed_stdin(ledger, monkeypatch):
    for k, v in PAID.items():
        monkeypatch.setenv(k, v)
    run = _fake()
    _call(run)
    cmd, kw = run.calls[1]
    assert cmd[:3] == ["agy", "conversations", "clean"]
    assert kw["stdin"] is subprocess.DEVNULL
    assert not set(PAID) & set(kw["env"])


def test_a_timeout_runs_no_clean_and_reraises(ledger):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        raise subprocess.TimeoutExpired(cmd, 1)

    with pytest.raises(subprocess.TimeoutExpired):
        _call(run, timeout=60)
    assert len(calls) == 1 and calls[0][:3] != ["agy", "conversations", "clean"]


@pytest.mark.parametrize(
    ("timeout", "want"),
    [(1, "1s"), (10, "9s"), (60, "54s"), (299, "269s"), (300, "270s"), (600, "570s")],
)
def test_print_timeout_is_always_shorter_than_the_subprocess_timeout(ledger, timeout, want):
    run = _fake()
    _call(run, timeout=timeout)
    cmd, kw = _main(run)
    got = cmd[cmd.index("--print-timeout") + 1]
    assert got == want
    assert int(got[:-1]) < timeout or timeout == 1  # one second cannot go lower


def test_the_gemini_base_url_and_any_google_cloud_variable_are_dropped(monkeypatch):
    extra = {
        "GOOGLE_GEMINI_BASE_URL": "http://x",
        "GOOGLE_CLOUD_LOCATION": "l",
        "GOOGLE_CLOUD_X": "y",
    }
    for k, v in extra.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("GOOGLE_FONTS_KEEP", "yes")
    env = llm_cli.agy_env()
    assert not set(extra) & set(env)
    assert env["GOOGLE_FONTS_KEEP"] == "yes"


def test_one_redirect_filter_serves_research_and_the_draft():
    redirect = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc"
    assert not ai._is_https_page(redirect)
    assert ai._is_https_page("https://en.wikipedia.org/wiki/X")
    data = {k: "" if v.get("type") == "string" else [] for k, v in ai.SCHEMA["properties"].items()}
    good = {"fact": "g", "source_url": "https://en.wikipedia.org/wiki/X"}
    data["suggested_facts"] = [{"fact": "f", "source_url": redirect}, good]
    # A grounding redirect is not a reason to retry the whole draft ...
    assert not any("suggested_facts" in p for p in ai.schema_problems(data))
    # ... the fact is dropped and the real page kept.
    assert ai._draft_from(data, [], "antigravity", {}).suggested_facts == [good]
    data["suggested_facts"] = [{"fact": "f", "source_url": "http://x.org/a"}]
    assert any("suggested_facts[0].source_url" in p for p in ai.schema_problems(data))


def test_dropped_redirect_facts_are_counted_in_a_warning():
    good = {"text": "a", "source_url": "https://en.wikipedia.org/wiki/X", "kind": "context"}
    redirect = {
        "text": "b",
        "source_url": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc",
        "kind": "context",
    }
    other = {"text": "c", "source_url": "", "kind": "context"}  # sourceless: not counted
    warnings: list[str] = []
    facts = research.parse(
        json.dumps({"facts": [good, redirect, redirect, other]}), warnings=warnings
    )
    assert [f.text for f in facts] == ["a"]
    assert warnings == ["research: 2 facts dropped (search-redirect source, not a page)"]
    clean: list[str] = []
    research.parse(json.dumps({"facts": [good]}), warnings=clean)
    assert clean == []


def test_the_run_collects_the_redirect_warning(ledger, tmp_path):
    from gomoveshift.journal_day import build

    redirect = {
        "text": "b",
        "source_url": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc",
        "kind": "context",
    }
    run = _agy_run(json.dumps({"facts": [redirect]}))
    result = SimpleNamespace(warnings=[], out=tmp_path)
    facts, record = build._research(result, "n", [], [], run, None, provider="antigravity")
    assert facts == [] and record["error"] == ""
    assert "research: 1 facts dropped (search-redirect source, not a page)" in result.warnings


@pytest.mark.parametrize(
    "reply",
    [
        '[{"old": "a.", "new": "b."}]',
        '{"items": [{"old": "a.", "new": "b."}]}',
        '{"sentences": "a. b."}',
        '{"sentences": [{"old": "a."}]}',
        "[1, 2]",
    ],
)
def test_a_rewrite_reply_of_the_wrong_shape_means_no_rewrite(ledger, reply):
    run = _agy_run(reply)
    got = ai.rewrite_sentences(["a."], "notes", backend="cli", run=run, provider="antigravity")
    assert got == {}


def _agy_out(response):
    return json.dumps({"status": "SUCCESS", "response": response,
                       "usage": {"input_tokens": 1, "output_tokens": 1}})  # fmt: skip


def test_two_answers_back_to_back_keep_the_last_one(ledger):
    """agy 1.5.30 (live, 2026-12-12) can return its JSON answer twice on two lines; the
    research and draft parsers then fail with "Extra data". The reply is the last answer."""
    first = json.dumps({"facts": [{"kind": "context", "text": "a"}]})
    last = json.dumps({"facts": [{"kind": "context", "text": "b"}]})
    reply = _call(_fake(stdout=_agy_out(first + "\n" + last + "\n")))
    assert json.loads(reply.text) == json.loads(last)


@pytest.mark.parametrize(
    "response",
    ['{"facts": []}\n', "Plain words, not JSON.", '{"a": 1} and then words', "[1] [2]"],
)
def test_a_single_answer_or_prose_is_left_alone(ledger, response):
    assert _call(_fake(stdout=_agy_out(response))).text.strip() == response.strip()


def test_a_failed_cli_call_is_logged_as_a_failed_call_not_a_bad_reply(ledger):
    def run(cmd, **kw):
        return SimpleNamespace(returncode=1, stdout="", stderr="agy print timeout after 4m30s")

    with pytest.raises(RuntimeError, match="print timeout"):
        llm_cli.run_prompt("journal_research", "p", "antigravity", run=run)
    (line,) = [json.loads(x) for x in ledger.read_text().splitlines()]
    assert line["counted"] is False
    assert line["why"] == "antigravity call failed (exit 1)"
