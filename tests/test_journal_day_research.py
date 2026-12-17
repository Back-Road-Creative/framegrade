"""``journal-day`` researches the day before the draft (journal_day/research.py)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from gomoveshift.journal_day import build, research
from tests.test_journal_day import NOTES, _cli, _model_json, _save, _scene

WATERFALL = (54.7586, -8.5142)
URL = "https://example.org/assaranca"
NOTES_DONEGAL = (
    "# Day 21\n\nWe stopped at the waterfall. A large piece of wood with carvings stood there.\n"
)


def _reply(facts):
    return SimpleNamespace(
        returncode=0, stdout=json.dumps({"result": json.dumps({"facts": facts})}), stderr=""
    )


FACTS = [
    {
        "text": "The waterfall near Ardara is Assaranca Waterfall.",
        "source_url": URL,
        "kind": "place-name",
        "name": "Assaranca Waterfall",
        "lat": WATERFALL[0],
        "lon": WATERFALL[1],
    },
    {"text": "It drops 10 m.", "source_url": "", "kind": "context"},
    {"text": "It is a bog oak.", "source_url": "http://plain.example/x", "kind": "identification"},
    {"text": "unidentified: the carved wooden post", "source_url": "", "kind": "identification"},
]


def test_parse_drops_sourceless_and_keeps_unidentified_marker():
    facts = research.research("n", [WATERFALL], ["Ardara"], run=lambda cmd, **kw: _reply(FACTS))
    assert [f.kind for f in facts] == ["place-name", "identification"]
    assert facts[0].source_url == URL and facts[0].lat == WATERFALL[0]
    assert facts[1].unidentified and facts[1].source_url == ""


def test_cli_allows_web_search_and_never_uses_bare_or_api_key():
    seen = {}

    def run(cmd, **kw):
        seen["cmd"] = cmd
        return _reply([])

    research.research("n", [], [], run=run)
    cmd = seen["cmd"]
    assert cmd[0] == "claude" and "-p" in cmd and "--bare" not in cmd
    assert "WebSearch" in cmd[cmd.index("--allowedTools") + 1]


def test_bad_json_raises_value_error():
    with pytest.raises(ValueError):
        research.research(
            "n",
            [],
            [],
            run=lambda cmd, **kw: SimpleNamespace(
                returncode=0, stdout=json.dumps({"result": "no json here"}), stderr=""
            ),
        )


def test_facts_text_turns_marker_into_do_not_name():
    facts = research.parse(json.dumps({"facts": FACTS}))
    text = research.facts_text(facts)
    assert f"(source: {URL})" in text
    assert "Do not name or explain the carved wooden post: no source identifies it." in text
    assert "Do not name or explain the carved wooden post" in text and "unidentified:" not in text


@pytest.fixture
def donegal(tmp_path):
    folder = tmp_path / "photos"
    folder.mkdir()
    t0 = datetime(2026, 12, 6, 10, 0)
    near = (WATERFALL[0] + 0.01, WATERFALL[1])  # about 1.1 km away
    for i in range(3):
        _save(folder / f"IMG_{i}.jpg", _scene(i), t0 + timedelta(minutes=10 * i), near)
    return SimpleNamespace(folder=folder)


def _run(donegal, tmp_path, drafts, **kw):
    out = tmp_path / "out"
    result = build.run(
        donegal.folder,
        NOTES_DONEGAL,
        21,
        out,
        "ireland-2026-11",
        backend=kw.pop("backend", "claude-cli"),
        runner=drafts,
        gps_originals=donegal.folder,
        **kw,
    )
    return result, out


def test_research_facts_reach_the_draft_and_name_the_photos(donegal, tmp_path):
    drafts = _cli(_model_json())
    result, out = _run(
        donegal, tmp_path, drafts, research=True, research_run=lambda cmd, **kw: _reply(FACTS)
    )
    prompt = drafts.calls[0][2]
    assert (
        "Assaranca Waterfall" in prompt
        and "Do not name or explain the carved wooden post" in prompt
    )
    md = (out / "research-facts.md").read_text()
    assert URL in md
    run = json.loads((out / "run.json").read_text())
    assert [f["kind"] for f in run["research"]["facts"]] == ["place-name", "identification"]
    assert {p["place"] for p in run["photos"]} == {"Assaranca Waterfall"}


def test_research_keeps_the_given_facts(donegal, tmp_path):
    drafts = _cli(_model_json())
    _run(
        donegal,
        tmp_path,
        drafts,
        facts="Ardara is in Donegal.",
        research=True,
        research_run=lambda cmd, **kw: _reply(FACTS),
    )
    assert "Ardara is in Donegal." in drafts.calls[0][2]
    assert "Assaranca Waterfall" in drafts.calls[0][2]


def test_research_off_by_default_and_with_ai_none(donegal, tmp_path):
    def boom(cmd, **kw):
        raise AssertionError("research ran")

    _run(donegal, tmp_path, _cli(_model_json()), research_run=boom)
    result, out = _run(donegal, tmp_path, None, backend="none", research=True, research_run=boom)
    assert not (out / "research-facts.md").exists()
    assert json.loads((out / "run.json").read_text())["research"] is None


def test_research_failure_warns_and_continues(donegal, tmp_path):
    def fail(cmd, **kw):
        return SimpleNamespace(returncode=1, stdout="", stderr="boom")

    result, out = _run(donegal, tmp_path, _cli(_model_json()), research=True, research_run=fail)
    assert any("research skipped" in w for w in result.warnings)
    assert result.draft is not None
    assert json.loads((out / "run.json").read_text())["research"]["facts"] == []


def test_no_research_flag_parses():
    from gomoveshift.cli.parser import _build_parser

    parse = _build_parser().parse_args
    assert parse(["journal-day", "p", "--notes", "n", "--no-research"]).no_research is True
    assert parse(["journal-day", "p", "--notes", "n"]).no_research is False
