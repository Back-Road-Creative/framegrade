"""The live acceptance script's checking logic (the script itself is never run by pytest)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

_PATH = Path(__file__).resolve().parents[1] / "tools" / "agy_acceptance.py"
_SPEC = importlib.util.spec_from_file_location("agy_acceptance", _PATH)
acc = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(acc)

ID_A = "54fd5fb6-f060-4f5d-967f-0a4100bab457"
ID_B = "e8ed82a8-4607-4a67-a298-f23c3d07b9cb"


def test_the_list_parser_reads_the_real_table_format():
    out = (
        "Saved conversations: 2 (total 1.0 MB)\n\n"
        "ID                                    SIZE      MODIFIED          STATUS  TITLE\n"
        f"{ID_A}  14.0 MB   2026-08-13 10:44  idle    Execute Plan\n"
        f"{ID_B}  1.6 MB    2026-08-12 21:45  idle    Audit Findings\n"
    )
    assert acc.parse_ids(out) == {ID_A, ID_B}


def test_the_recorder_notes_each_clean_and_each_model_call():
    calls = []

    def real(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    rec = acc.Recorder(real)
    rec(["agy", "--print", "p", "--output-format", "json"], timeout=1)
    rec(["agy", "conversations", "clean", "-y", ID_A], timeout=1)
    assert rec.model_calls == 1 and rec.cleaned == [ID_A]
    assert len(calls) == 2


def test_one_clean_per_call_with_a_real_id_that_is_gone_passes():
    assert acc.clean_problems(3, [ID_A, ID_B, "c" * 36], {"x"}) == []


def test_an_empty_run_does_not_pass():
    assert acc.clean_problems(0, [], set())


def test_a_missing_or_empty_id_fails():
    assert acc.clean_problems(2, [ID_A], set())  # one call, no clean
    assert acc.clean_problems(1, [""], set())  # an empty id


def test_an_id_still_listed_fails():
    problems = acc.clean_problems(1, [ID_A], {ID_A})
    assert any(ID_A in p for p in problems)
