"""A draft whose model call times out ends as a draft error, never a traceback."""

from __future__ import annotations

import subprocess

import pytest

from gomoveshift.journal_day import ai
from tests.test_journal_day import _cli, _model_json
from tests.test_journal_day_research import _run, donegal  # noqa: F401  (fixture)


def _timeout(cmd, **kw):
    raise subprocess.TimeoutExpired(cmd, 600)


def test_fresh_draft_timeout_is_a_draft_error(donegal, tmp_path):  # noqa: F811
    result, _ = _run(donegal, tmp_path, _timeout)
    assert result.draft is None
    assert result.errors
    assert "timed out" in result.errors[0]


def test_kept_draft_rewrite_timeout_is_a_draft_error(donegal, tmp_path, monkeypatch):  # noqa: F811
    _run(donegal, tmp_path, _cli(_model_json()))  # saves draft.json
    monkeypatch.setattr(ai, "_problems", lambda *a, **k: {"flagged": ["x"], "added": []})

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("claude", 600)

    monkeypatch.setattr(ai, "rewrite_sentences", slow)
    result, _ = _run(donegal, tmp_path, _cli(_model_json()))
    assert result.draft is None
    assert result.errors


@pytest.mark.parametrize("exc", [OSError("no such file"), subprocess.CalledProcessError(1, "x")])
def test_other_subprocess_failures_are_draft_errors(donegal, tmp_path, exc):  # noqa: F811
    def boom(cmd, **kw):
        raise exc

    result, _ = _run(donegal, tmp_path, boom)
    assert result.draft is None
    assert result.errors
