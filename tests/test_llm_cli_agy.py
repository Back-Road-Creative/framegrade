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


def test_research_sends_its_format_with_web_on_and_a_capped_timeout(ledger):
    run = _agy_run('{"facts": []}')
    research.research("notes", [], [], run=run, provider="antigravity")
    schema, cmd = _schema_of(run)
    assert schema == research._SCHEMA
    assert _settings(cmd)["permissions"]["deny"] == ["command(*)"]
    assert cmd[cmd.index("--print-timeout") + 1] == "270s"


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
