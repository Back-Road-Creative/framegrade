"""Prove, for free, that an Antigravity run cannot be charged and has quota left.

Antigravity (the ``agy`` command) runs on plan quota: a 5-hour window and a weekly
window. Before any model call :func:`check` asks only the free commands (``/config``,
``/usage``, ``/credits``, ``models``, ``--version``; none spends quota), always under the
cost lock, with stdin closed. It is ready only when credits are off, no cloud project or
model provider is set, the pinned model exists and every quota bucket is at or above the
floor. FAIL CLOSED: a missing key, a wrong type, non-JSON, a non-zero exit or a timeout
is "not ready" with a reason, never "fine". ``gomoveshift llm-check`` prints the result
and ``journal-day`` runs the same check first (exit :data:`EXIT_WRITER_WAIT` when not
ready, so the caller can wait for ``retry_at``).
"""

from __future__ import annotations

import json
import os
import subprocess

from . import llm_cli

EXIT_WRITER_WAIT = 76  # EX_TEMPFAIL neighbour: not ready, wait until retry_at and run again
WRITER = "antigravity"
FLOOR_ENV = "GMS_AGY_QUOTA_FLOOR"
MODEL_ENV = "GMS_AGY_MODEL"
DEFAULT_FLOOR = 0.10
AGY_MODEL = "gemini-4-hydrogen-high"
TIMEOUT = 30
# Byte-identical to what llm_cli passes to the model call (json.dumps of its _AGY_SETTINGS).
LOCK = json.dumps({"useG1Credits": False, "permissions": {"deny": ["command(*)"]}})
NO_CHECK = "no check for this writer"


class WriterWaitError(Exception):
    """The pre-run check failed; ``args[0]`` is the :func:`check` result. Callers exit
    :data:`EXIT_WRITER_WAIT` after printing :func:`line`."""


class _NotReadyError(Exception):
    pass


def _ask(run, argv: list[str]) -> str:
    try:
        proc = run(argv, capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise _NotReadyError(f"{' '.join(argv[:3])}: timed out after {TIMEOUT}s") from None
    except (subprocess.SubprocessError, OSError, ValueError) as exc:  # ValueError: bad bytes
        raise _NotReadyError(f"agy not runnable ({exc})") from None
    if proc.returncode != 0:
        raise _NotReadyError(f"{' '.join(argv[:3])}: exit {proc.returncode}")
    return proc.stdout or ""


def _slash(run, name: str) -> dict:
    """``command.data`` of a free slash command's JSON reply."""
    out = _ask(
        run,
        ["agy", "--print", f"/{name}", "--output-format", "json", "--settings", LOCK],
    )
    try:
        env = json.loads(out)
    except ValueError:
        raise _NotReadyError(f"/{name}: not JSON") from None
    cmd = env.get("command") if isinstance(env, dict) else None
    data = cmd.get("data") if isinstance(cmd, dict) else None
    if not isinstance(data, dict):
        raise _NotReadyError(f"/{name}: no command.data in the reply")
    return data


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _credits_from(run) -> int | float:
    n = _slash(run, "credits").get("remaining_credits")
    if not _is_num(n):
        raise _NotReadyError("/credits: remaining_credits is missing or not a number")
    return n


def read_credits(run=subprocess.run) -> tuple[int | float | None, str]:
    """``(remaining_credits, "")``, or ``(None, why)`` when it can't be read."""
    try:
        return _credits_from(run), ""
    except _NotReadyError as exc:
        return None, str(exc)


def _cost_problems(run) -> list[str]:
    cfg = _slash(run, "config").get("config")
    if not isinstance(cfg, dict):
        raise _NotReadyError("/config: no command.data.config")
    out = []
    flag = cfg.get("useG1Credits")
    if not isinstance(flag, bool):
        out.append("useG1Credits is missing or not a boolean")
    elif flag:
        out.append("useG1Credits is on (the run could be charged)")
    if "gcp" not in cfg:
        out.append("gcp is missing from the config")
    elif cfg["gcp"] not in (None, ""):
        out.append("gcp is set (billed to a cloud project)")
    if "modelProvider" not in cfg:
        out.append("modelProvider is missing from the config")
    elif cfg["modelProvider"] not in (None, ""):
        out.append("modelProvider is set (not the plan's own model)")
    return out


def _buckets(run) -> list[dict]:
    groups = _slash(run, "usage").get("groups")
    if not isinstance(groups, list) or not groups:
        raise _NotReadyError("/usage: no quota groups in the reply")
    out = []
    for group in groups:
        buckets = group.get("buckets") if isinstance(group, dict) else None
        if not isinstance(buckets, list) or not buckets:
            raise _NotReadyError("/usage: a quota group has no buckets")
        for b in buckets:
            b = b if isinstance(b, dict) else {}
            frac, reset, window = b.get("remaining_fraction"), b.get("reset_time"), b.get("window")
            if not (
                _is_num(frac)
                and 0 <= frac <= 1
                and isinstance(reset, str)
                and reset.strip()
                and isinstance(window, str)
                and window.strip()
            ):
                raise _NotReadyError(
                    "/usage: a bucket lacks window, remaining_fraction or reset_time"
                )
            out.append({"window": window, "remaining": frac, "reset": reset})
    return out


def _model_ids(run) -> list[str]:
    ids = []
    for line in _ask(run, ["agy", "models"]).splitlines():
        first = line.split("\t", 1)[0].strip()
        if first and " " not in first and not first.endswith("..."):
            ids.append(first)
    return ids


def check(writer: str, run=subprocess.run, env=None) -> dict:
    """The readiness record for ``writer``; see the module docstring. Never raises."""
    env = os.environ if env is None else env
    model = (env.get(MODEL_ENV) or "").strip() or AGY_MODEL
    name = writer.strip().lower() if isinstance(writer, str) else ""
    result = {
        "writer": name or str(writer), "ready": True, "reason": NO_CHECK, "retry_at": None,
        "version": None, "model": None, "quota": [], "credits": None,
    }  # fmt: skip
    if name not in llm_cli.PROVIDERS:
        result["ready"], result["reason"] = False, f"unknown writer {writer!r}"
        return result
    if name != WRITER:
        return result
    result["model"] = model
    reasons: list[str] = []

    def step(fn):
        try:
            return fn()
        except _NotReadyError as exc:
            reasons.append(str(exc))
        except Exception as exc:  # an unknown shape is never fine; check() never raises
            reasons.append(f"unexpected reply ({type(exc).__name__}: {exc})")
        return None

    try:
        floor = float(env.get(FLOOR_ENV) or DEFAULT_FLOOR)
        if not 0 <= floor <= 1:
            raise ValueError
    except ValueError:
        floor = None
        reasons.append(f"{FLOOR_ENV} is not a number between 0 and 1")
    version = step(lambda: _ask(run, ["agy", "--version"]).strip())
    result["version"] = version or None
    if version is not None and not version:
        reasons.append("agy --version printed nothing")
    reasons += step(lambda: _cost_problems(run)) or []
    quota = step(lambda: _buckets(run))
    if quota is not None:
        result["quota"] = quota
        if floor is not None:
            low = [b for b in quota if b["remaining"] < floor]
            if low:
                names = ", ".join(f"{b['window']} {b['remaining']:.0%}" for b in low)
                reasons.append(f"quota under the {floor:.0%} floor: {names}")
                result["retry_at"] = max(b["reset"] for b in low)
    result["credits"] = step(lambda: _credits_from(run))
    ids = step(lambda: _model_ids(run))
    if ids is not None and model not in ids:
        reasons.append(f"pinned model {model} is not in `agy models`")
    if reasons:
        result["ready"], result["reason"] = False, "; ".join(reasons)
    else:
        result["reason"] = "ready: credits off, no cloud project, quota above the floor"
    return result


def line(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))
