"""``gomoveshift narrate``: owner-voice voice-over, CPU only, approved settings."""

from __future__ import annotations

import json
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from gomoveshift import narration
from gomoveshift.cli.parser import _build_parser as build_parser

SR = 1000  # tiny rate keeps the fake audio small


class FakeTTS:
    sample_rate = SR


class FakeModel:
    def __init__(self):
        self.calls: list[dict] = []
        self.tts_model = FakeTTS()

    def generate(self, **kw):
        self.calls.append(kw)
        return np.full(SR // 2, 0.25, dtype=np.float32)  # 0.5 s


def _ref(tmp_path: Path) -> Path:
    ref = tmp_path / "ref.wav"
    ref.write_bytes(b"reference-bytes")
    return ref


def _run(tmp_path, text, model=None, say_as=None, name="v"):
    model = model or FakeModel()
    receipt = narration.narrate(
        text,
        out=tmp_path / f"{name}.wav",
        reference=_ref(tmp_path),
        model_path="/models/x",
        say_as=say_as,
        model_factory=lambda path: model,
        meminfo_text="MemAvailable:   20000000 kB\n",
    )
    return model, receipt


def test_split_sentences():
    assert narration.split_sentences("One. Two!  Three? Four") == ["One.", "Two!", "Three?", "Four"]


def test_say_as_whole_word_case_sensitive():
    m = dict(narration.BUILTIN_SAY_AS)
    out = narration.apply_say_as("Donegal and Errigal. Donegalish, donegal.", m)
    assert out == "Dunnygawl and Errigal. Donegalish, donegal."


def test_custom_say_as_merges_over_builtin(tmp_path):
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"Donegal": "Dun-a-gal", "Sligo": "Slygo"}))
    m = narration.load_say_as(f)
    assert m["Donegal"] == "Dun-a-gal" and m["Sligo"] == "Slygo"
    assert narration.load_say_as(None) == narration.BUILTIN_SAY_AS


def test_generate_kwargs_style_and_pause(tmp_path):
    model, receipt = _run(tmp_path, "Hello Donegal. Second one.")
    assert len(model.calls) == 2
    c = model.calls[0]
    assert c["text"] == "(relaxed, warm storyteller, unhurried, with feeling)Hello Dunnygawl."
    assert c["inference_timesteps"] == 6
    assert c["cfg_value"] == 2.0
    assert c["retry_badcase"] is False
    assert c["reference_wav_path"].endswith("ref.wav")
    with wave.open(str(tmp_path / "v.wav")) as w:
        assert w.getframerate() == SR
        assert w.getnframes() == 500 + 700 + 500  # two lines + 0.7 s gap
    assert receipt["total_audio_seconds"] == pytest.approx(1.7)


def test_cache_reuse_after_one_sentence_changes(tmp_path):
    model, _ = _run(tmp_path, "Alpha one. Beta two. Gamma three.")
    assert len(model.calls) == 3
    model2, receipt = _run(tmp_path, "Alpha one. Beta changed. Gamma three.")
    assert len(model2.calls) == 1
    assert [s["status"] for s in receipt["sentences"]] == ["reused", "made", "reused"]


def test_receipt_contents(tmp_path):
    _run(tmp_path, "Hello Donegal. Bye.")
    r = json.loads((tmp_path / "v.receipt.json").read_text())
    assert r["settings"]["inference_timesteps"] == 6
    assert r["settings"]["cfg_value"] == 2.0
    assert r["settings"]["pause_seconds"] == 0.7
    assert r["settings"]["style"].startswith("(relaxed")
    assert r["say_as"] == {"Donegal": "Dunnygawl"}
    s = r["sentences"][0]
    assert s["text"] == "Hello Dunnygawl."
    assert len(s["cache_key"]) == 64 and s["status"] == "made"
    assert s["seconds"] == pytest.approx(0.5)
    assert "generation_seconds" in r and r["peak_rss_gb"] >= 0
    assert (tmp_path / "v.lines" / f"{s['cache_key']}.wav").exists()


def test_cuda_visible_refused():
    class Cuda:
        @staticmethod
        def is_available():
            return True

    class T:
        cuda = Cuda

    with pytest.raises(narration.NarrationError, match="CUDA"):
        narration.assert_cpu_only(T)


def test_low_memory_refused(tmp_path):
    with pytest.raises(narration.NarrationError, match="12"):
        narration.narrate(
            "Hi.",
            out=tmp_path / "v.wav",
            reference=_ref(tmp_path),
            model_path="/m",
            model_factory=lambda p: FakeModel(),
            meminfo_text="MemAvailable:   8000000 kB\n",
        )


def test_missing_voxcpm_is_one_line_error(monkeypatch):
    import builtins

    real = builtins.__import__

    def fake(name, *a, **k):
        if name.split(".")[0] in ("voxcpm", "torch"):
            raise ImportError(name)
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(narration.NarrationError) as e:
        narration.load_voxcpm("/m")
    assert "\n" not in str(e.value) and "gomoveshift[voice]" in str(e.value)


def test_dry_run_loads_no_model(tmp_path, capsys):
    script = tmp_path / "s.txt"
    script.write_text("Hello Donegal. Errigal stands.")
    args = build_parser().parse_args(
        ["narrate", str(script), "--out", str(tmp_path / "v.wav"),
         "--reference", str(_ref(tmp_path)), "--dry-run"]
    )  # fmt: skip
    from gomoveshift.cli.handlers.narrate import cmd_narrate

    def boom(path):
        raise AssertionError("model loaded")

    assert cmd_narrate(args, model_factory=boom) == 0
    out = capsys.readouterr().out
    assert "Dunnygawl" in out and "Errigal" in out and "inference_timesteps" in out
    assert "estimated" in out
    assert not (tmp_path / "v.wav").exists()


def test_model_required_without_env(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GOMOVESHIFT_VOICE_MODEL", raising=False)
    script = tmp_path / "s.txt"
    script.write_text("Hi.")
    args = build_parser().parse_args(
        ["narrate", str(script), "--out", str(tmp_path / "v.wav"), "--reference", str(_ref(tmp_path))]
    )  # fmt: skip
    from gomoveshift.cli.handlers.narrate import cmd_narrate

    assert cmd_narrate(args) == 2


def _stub_ffmpeg(monkeypatch, voice_s, video_s):
    calls = []

    def run(cmd, **kw):
        calls.append(list(cmd))
        if cmd[0] == "ffprobe":
            dur = voice_s if str(cmd[-1]).endswith("v.wav") else video_s
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{dur}\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(narration.subprocess, "run", run)
    return calls


def test_mux_refuses_voice_longer_than_video(tmp_path, monkeypatch):
    calls = _stub_ffmpeg(monkeypatch, voice_s=30.0, video_s=20.0)
    with pytest.raises(narration.NarrationError, match="longer"):
        narration.mux_voice(tmp_path / "v.wav", tmp_path / "in.mp4", tmp_path / "o.mp4")
    assert not any(c[0] == "ffmpeg" for c in calls)


def test_mux_ducks_and_copies_video(tmp_path, monkeypatch):
    calls = _stub_ffmpeg(monkeypatch, voice_s=10.0, video_s=20.0)
    narration.mux_voice(tmp_path / "v.wav", tmp_path / "in.mp4", tmp_path / "o.mp4")
    cmd = next(c for c in calls if c[0] == "ffmpeg")
    assert "sidechaincompress" in " ".join(cmd)
    assert cmd[cmd.index("-c:v") + 1] == "copy"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs real ffmpeg")
def test_mux_keeps_the_whole_video_when_the_voice_is_shorter(tmp_path):
    """Real ffmpeg: a 1 s voice over a 4 s clip must not cut the clip to 1 s."""
    video, voice, out = tmp_path / "v.mp4", tmp_path / "vo.wav", tmp_path / "out.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=4",
         "-f", "lavfi", "-i", "sine=f=220:d=4", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(video)],
        check=True,
    )  # fmt: skip
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=1", str(voice)], check=True
    )  # fmt: skip
    narration.mux_voice(voice, video, out)
    assert narration._duration(out) == pytest.approx(4.0, abs=0.2)
