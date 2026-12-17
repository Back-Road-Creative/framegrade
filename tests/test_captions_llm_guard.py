"""photos generate runs the Antigravity llm-check before any selection, as journal-day does."""

from types import SimpleNamespace

import pytest

from gomoveshift import llm_cli, llm_guard
from gomoveshift.cli.handlers import photos as photos_handler
from gomoveshift.pipeline.photos.caption_generator import CaptionGenerator

NOT_READY = {
    "writer": "antigravity", "ready": False, "reason": "AI credits are on", "retry_at": "T",
    "version": "1", "model": "m", "quota": [], "credits": 5,
}  # fmt: skip


@pytest.fixture
def checks(monkeypatch):
    monkeypatch.delenv("GMS_LLM", raising=False)
    monkeypatch.setattr(llm_cli.shutil, "which", lambda c: "/bin/" + c)
    calls = []
    monkeypatch.setattr(llm_guard, "check", lambda w, **k: calls.append(w) or NOT_READY)
    return calls


def _gen(tmp_path, *flags):
    gen = CaptionGenerator(caption_dir=tmp_path)
    gen.llm_flags = list(flags)
    return gen


def test_refuses_with_the_guard_result_before_selection(checks, tmp_path):
    with pytest.raises(llm_guard.WriterWaitError) as err:
        _gen(tmp_path, "captions=antigravity").ensure_week_unwritten("2026-01-05")
    assert err.value.args[0] == NOT_READY
    assert checks == ["antigravity"]


def test_passes_when_ready(checks, monkeypatch, tmp_path):
    monkeypatch.setattr(llm_guard, "check", lambda w, **k: {**NOT_READY, "ready": True})
    path = _gen(tmp_path, "captions=antigravity").ensure_week_unwritten("2026-01-05")
    assert path == tmp_path / "2026-01-05_captions.yaml"


def test_no_check_for_the_claude_writer(checks, tmp_path):
    _gen(tmp_path).ensure_week_unwritten("2026-01-05")
    assert checks == []


def test_no_check_for_another_provider(checks, tmp_path):
    _gen(tmp_path, "captions=gemini").ensure_week_unwritten("2026-01-05")
    assert checks == []


def test_photos_generate_exits_76_with_the_guard_line(monkeypatch, capsys):
    class FakeOrchestrator:
        def __init__(self, **kw):
            self.caption_gen = SimpleNamespace(llm_flags=[])

        def generate_batch(self, **kw):
            raise llm_guard.WriterWaitError(NOT_READY)

    from gomoveshift.pipeline.photos import orchestrator as orch

    monkeypatch.setattr(orch, "PhotoOrchestrator", FakeOrchestrator)
    args = SimpleNamespace(
        photos_command="generate", voice=None, week="2026-01-05", count=1, llm=[]
    )
    assert photos_handler.cmd_photos(args, None) == 76 == llm_guard.EXIT_WRITER_WAIT
    assert capsys.readouterr().err.strip().splitlines()[-1] == llm_guard.line(NOT_READY)
