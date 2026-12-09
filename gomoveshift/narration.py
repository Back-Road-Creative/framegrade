"""Owner-voice voice-over from a short script (``gomoveshift narrate``).

Uses the VoxCPM2 model on CPU only, with the settings the owner approved by ear
on 2026-12-08 (see ``docs/pipeline/199-narration.md``). torch and voxcpm are
the optional ``voice`` extra and are imported only inside :func:`load_voxcpm`.
Tests inject a fake model through ``model_factory``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import wave
from pathlib import Path
from typing import Callable

import numpy as np

__all__ = [
    "BUILTIN_SAY_AS",
    "NarrationError",
    "apply_say_as",
    "assert_cpu_only",
    "estimate_seconds",
    "load_say_as",
    "load_voxcpm",
    "mux_voice",
    "narrate",
    "split_sentences",
]

BUILTIN_SAY_AS = {"Donegal": "Dunnygawl"}  # "Errigal" stays as spelled (owner pick E1)
STYLE = "(relaxed, warm storyteller, unhurried, with feeling)"
PAUSE_SECONDS = 0.7
INFERENCE_TIMESTEPS = 6
CFG_VALUE = 2.0
RETRY_BADCASE = False
MIN_MEM_AVAILABLE_GB = 12.0
TORCH_THREADS = 4
SLOWDOWN = 16  # measured: 62 s of voice took 17 min on this PC
SECONDS_PER_CHAR_AUDIO = 1 / 15  # rough speech rate, for the dry-run estimate
INSTALL_HINT = "voxcpm is not installed: pip install 'gomoveshift[voice]'"


class NarrationError(RuntimeError):
    """A refusal or failure the CLI prints as one line."""


def split_sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


def load_say_as(path: Path | None) -> dict[str, str]:
    merged = dict(BUILTIN_SAY_AS)
    if path is not None:
        extra = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(extra, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in extra.items()
        ):
            raise NarrationError(f"{path}: say-as file must be a JSON object of word -> respelling")
        merged.update(extra)
    return merged


def apply_say_as(text: str, say_as: dict[str, str]) -> str:
    """Whole-word, case-sensitive respelling."""
    for word, spoken in say_as.items():
        text = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", lambda _m, s=spoken: s, text)
    return text


def estimate_seconds(sentences: list[str]) -> float:
    return sum(len(s) for s in sentences) * SECONDS_PER_CHAR_AUDIO * SLOWDOWN


def _settings() -> dict:
    return {
        "style": STYLE,
        "pause_seconds": PAUSE_SECONDS,
        "inference_timesteps": INFERENCE_TIMESTEPS,
        "cfg_value": CFG_VALUE,
        "retry_badcase": RETRY_BADCASE,
        "torch_threads": TORCH_THREADS,
        "device": "cpu",
    }


def settings() -> dict:
    return _settings()


def assert_memory(meminfo_text: str | None = None) -> None:
    if meminfo_text is None:
        meminfo_text = Path("/proc/meminfo").read_text()
    m = re.search(r"^MemAvailable:\s+(\d+)\s*kB", meminfo_text, re.M)
    if not m:
        raise NarrationError("cannot read MemAvailable from /proc/meminfo")
    gb = int(m.group(1)) / 1024 / 1024
    if gb < MIN_MEM_AVAILABLE_GB:
        raise NarrationError(
            f"only {gb:.1f} GB memory available; narrate needs at least "
            f"{MIN_MEM_AVAILABLE_GB:.0f} GB (peak use measured 11.1 GB)"
        )


def assert_cpu_only(torch_module) -> None:
    if torch_module.cuda.is_available():
        raise NarrationError(
            "CUDA is visible to torch; narrate is CPU only (CUDA_VISIBLE_DEVICES='')"
        )


def load_voxcpm(model_path: str):
    """Load VoxCPM on CPU. Lazy imports: torch and voxcpm are the ``voice`` extra."""
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    try:
        import torch
        from voxcpm import VoxCPM
    except ImportError as exc:
        raise NarrationError(INSTALL_HINT) from exc
    assert_cpu_only(torch)
    torch.set_num_threads(TORCH_THREADS)
    return VoxCPM.from_pretrained(model_path, device="cpu", optimize=False, load_denoiser=False)


def _peak_rss_gb() -> float | None:
    try:
        import resource  # POSIX only; the package must still import on Windows
    except ImportError:
        return None
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1048576, 2)


def _sha(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def _file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _to_int16(wav) -> np.ndarray:
    a = np.asarray(wav, dtype=np.float32).reshape(-1)
    return (np.clip(a, -1.0, 1.0) * 32767).astype(np.int16)


def _write_wav(path: Path, pcm: np.ndarray, rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    tmp.replace(path)


def _read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16), w.getframerate()


def narrate(
    text: str,
    *,
    out: Path,
    reference: Path,
    model_path: str,
    say_as: dict[str, str] | None = None,
    model_factory: Callable[[str], object] = load_voxcpm,
    meminfo_text: str | None = None,
) -> dict:
    """Speak ``text`` into ``out`` (WAV) and write ``<out stem>.receipt.json``."""
    out, reference = Path(out), Path(reference)
    if not reference.is_file():
        raise NarrationError(f"reference wav not found: {reference}")
    say_as = dict(BUILTIN_SAY_AS if say_as is None else say_as)
    sentences = [apply_say_as(s, say_as) for s in split_sentences(text)]
    if not sentences:
        raise NarrationError("the script has no sentences")
    assert_memory(meminfo_text)
    ref_sha = _file_sha(reference)
    cfg = _settings()
    lines_dir = out.with_name(out.stem + ".lines")

    def key(s: str) -> str:
        return _sha(s, STYLE, json.dumps(cfg, sort_keys=True), ref_sha, str(model_path))

    model = None
    rate = None
    started = time.time()
    pieces: list[np.ndarray] = []
    rows: list[dict] = []
    for s in sentences:
        k = key(s)
        cached = lines_dir / f"{k}.wav"
        if cached.is_file():
            pcm, line_rate = _read_wav(cached)
            status = "reused"
        else:
            if model is None:
                model = model_factory(str(model_path))
            line_rate = int(model.tts_model.sample_rate)
            wav = model.generate(
                text=STYLE + s,
                cfg_value=CFG_VALUE,
                inference_timesteps=INFERENCE_TIMESTEPS,
                reference_wav_path=str(reference),
                retry_badcase=RETRY_BADCASE,
            )
            pcm = _to_int16(wav)
            _write_wav(cached, pcm, line_rate)
            status = "made"
        if rate is None:
            rate = line_rate
        elif rate != line_rate:
            raise NarrationError(
                "cached line sample rate differs from the model's; clear the .lines folder"
            )
        rows.append(
            {"text": s, "cache_key": k, "seconds": round(len(pcm) / rate, 3), "status": status}
        )
        pieces.append(pcm)
    gap = np.zeros(int(rate * PAUSE_SECONDS), dtype=np.int16)
    parts: list[np.ndarray] = []
    for i, pcm in enumerate(pieces):
        if i:
            parts.append(gap)
        parts.append(pcm)
    full = np.concatenate(parts)
    _write_wav(out, full, rate)
    receipt = {
        "script_sentences": len(sentences),
        "settings": cfg,
        "model_path": str(model_path),
        "reference": str(reference),
        "reference_sha256": ref_sha,
        "say_as": say_as,
        "sentences": rows,
        "total_audio_seconds": round(len(full) / rate, 3),
        "generation_seconds": round(time.time() - started, 1),
        "peak_rss_gb": _peak_rss_gb(),
    }
    out.with_name(out.stem + ".receipt.json").write_text(
        json.dumps(receipt, indent=2) + "\n", encoding="utf-8"
    )
    return receipt


def _duration(path: Path) -> float:
    proc = subprocess.run(  # noqa: S603 - fixed argv
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    if proc.returncode != 0:
        raise NarrationError(f"ffprobe failed on {path}: {proc.stderr[-200:]}")
    return float(proc.stdout.strip())


_DUCK = (
    "[1:a]apad,asplit=2[sc][vo];"  # pad: a short voice must not cut the video
    "[0:a][sc]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[duck];"
    "[duck]apad[duckp];[duckp][vo]amix=inputs=2:duration=first:normalize=0[a]"
)


def mux_voice(voice: Path, video: Path, out: Path) -> None:
    """Mix ``voice`` over the video's own sound, ducking it; video stream copied."""
    v_len, vid_len = _duration(Path(voice)), _duration(Path(video))
    if v_len > vid_len:
        raise NarrationError(
            f"the voice ({v_len:.1f} s) is longer than the video ({vid_len:.1f} s)"
        )
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-y", "-i", str(video), "-i", str(voice),
           "-filter_complex", _DUCK, "-map", "0:v:0", "-map", "[a]",
           "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{vid_len:.3f}", str(out)]  # fmt: skip
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)  # noqa: S603
    if proc.returncode != 0:
        raise NarrationError(f"ffmpeg mux failed (rc={proc.returncode}): {proc.stderr[-300:]}")
