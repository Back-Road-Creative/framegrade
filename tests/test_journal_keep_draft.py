"""A rerun into the same out folder keeps the previous draft: it re-checks it against the
current notes and facts, and asks the model to rewrite only the sentences still flagged."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from test_journal_day import NOTES, _model_json
from test_journal_day import day as _day_fixture

from gomoveshift.journal_day import build

day = pytest.fixture(name="day")(_day_fixture.__wrapped__)

INVENTED = "Bright gulls wheeled above stormy cobalt headlands."
GOOD = "When the wind rose later on, we headed back for tea."
HINTS = {
    "place": "Kilcrohane, Sheep's Head",
    "country": "Ireland",
    "county": "Cork",
    "area": "Sheep's Head",
}


def _fake(calls, bad=INVENTED, rewrite=GOOD):
    """A fake ``claude -p``: the first-draft prompt gets a draft whose second paragraph is
    ``bad``; the sentence-rewrite prompt gets ``rewrite`` for each sentence sent."""

    def runner(cmd, **kw):
        prompt = cmd[2]
        calls.append(prompt)
        if "REWRITE ONLY THESE SENTENCES" in prompt:
            wanted = json.loads(prompt.split("SENTENCES_JSON:", 1)[1].strip().splitlines()[0])
            reply = {"sentences": [{"old": s, "new": rewrite} for s in wanted]}
        else:
            data = _model_json()
            data["paragraphs"][1]["text"] = bad
            reply = data
        return SimpleNamespace(
            returncode=0, stdout=json.dumps({"result": json.dumps(reply)}), stderr=""
        )

    return runner


def _run(day, out, runner, notes=NOTES, facts="", **kw):
    return build.run(
        day.folder, notes, 12, out, "ireland-2026-11", backend="claude-cli", runner=runner,
        gazetteer=day.gaz, hints=HINTS, facts=facts, **kw,
    )  # fmt: skip


def _texts(result):
    return [p["text"] for p in result.draft.paragraphs]


def test_second_run_with_the_same_notes_and_no_flags_makes_no_model_call(day, tmp_path):
    out = tmp_path / "out"
    calls: list = []
    first = _run(day, out, _fake(calls, bad=GOOD))
    assert first.draft_status == "draft: written fresh" and calls
    calls.clear()
    second = _run(day, out, _fake(calls, bad=GOOD))
    assert calls == []
    assert second.draft_status == "draft: kept from previous run"
    assert _texts(second) == _texts(first)


def test_an_added_facts_line_clears_a_flag_without_a_model_call(day, tmp_path):
    out = tmp_path / "out"
    calls: list = []
    first = _run(day, out, _fake(calls))
    assert INVENTED in _texts(first)[1]
    calls.clear()
    second = _run(day, out, _fake(calls), facts=INVENTED)
    assert calls == []
    assert second.draft_status == "draft: kept from previous run"
    assert _texts(second) == _texts(first)


def test_a_flagged_sentence_is_rewritten_and_the_others_stay_identical(day, tmp_path):
    out = tmp_path / "out"
    calls: list = []
    first = _run(day, out, _fake(calls))
    calls.clear()
    second = _run(day, out, _fake(calls))
    assert len(calls) == 1 and "REWRITE ONLY THESE SENTENCES" in calls[0]
    assert second.draft_status == "draft: kept, 1 sentence rewritten"
    assert _texts(second)[0] == _texts(first)[0]
    assert _texts(second)[1] == GOOD
    assert second.draft.social_text == first.draft.social_text
    assert not any("cobalt" in w for w in second.warnings)
    # The rewrite is saved: a third run keeps it with no call.
    calls.clear()
    third = _run(day, out, _fake(calls))
    assert calls == [] and _texts(third) == _texts(second)


def test_changed_notes_write_a_fresh_draft(day, tmp_path):
    out = tmp_path / "out"
    calls: list = []
    _run(day, out, _fake(calls, bad=GOOD))
    calls.clear()
    second = _run(day, out, _fake(calls, bad=GOOD), notes=NOTES + "\n\nWe had soup.")
    assert calls and second.draft_status == "draft: written fresh"


def test_fresh_draft_flag_writes_a_fresh_draft(day, tmp_path):
    out = tmp_path / "out"
    calls: list = []
    _run(day, out, _fake(calls, bad=GOOD))
    calls.clear()
    second = _run(day, out, _fake(calls, bad=GOOD), fresh_draft=True)
    assert calls and second.draft_status == "draft: written fresh"


def test_the_cli_flag_reaches_the_build():
    from gomoveshift.cli.parser import _build_parser

    args = _build_parser().parse_args(["journal-day", "p", "--notes", "n", "--fresh-draft"])
    assert args.fresh_draft is True
    assert _build_parser().parse_args(["journal-day", "p", "--notes", "n"]).fresh_draft is False
