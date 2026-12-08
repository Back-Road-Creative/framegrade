"""One model call through the vendor's own signed-in command line, per step.

Each model step (``research``, ``draft``, ``captions``) runs on Claude by default;
``--llm STEP=PROVIDER`` (journal-day) or ``GMS_LLM`` (``step=provider`` pairs, comma
separated; the flag wins) picks ``gemini`` or ``chatgpt`` instead. Providers are only
the vendors' first-party commands, signed in on this machine: ``claude`` (Claude
Code), ``gemini`` (Gemini CLI) and ``codex`` (ChatGPT's Codex CLI). No API key, SDK
or HTTP call, and no key variable is read.

Every call lands in the spend ledger (:mod:`gomoveshift.spend`): the counts when the
reply carries them, else ``not_counted``. A count is never estimated.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from typing import NamedTuple

from . import spend

ENV = "GMS_LLM"
STEPS = ("research", "draft", "captions")
PROVIDERS = ("claude", "gemini", "chatgpt")
DEFAULT = "claude"
COMMAND = {"claude": "claude", "gemini": "gemini", "chatgpt": "codex"}
STEP_NAME = {"research": "journal_research", "draft": "journal_draft", "captions": "photo_captions"}


class Reply(NamedTuple):
    text: str
    usage: dict | None  # ledger keys (input_tokens, output_tokens), None when not reported
    model: str


def resolve(flags, env) -> dict[str, str]:
    """``{step: provider}``, Claude where nothing is chosen. Raises ``ValueError``."""
    chosen = dict.fromkeys(STEPS, DEFAULT)
    pairs = [p for p in str(env.get(ENV, "")).split(",") if p.strip()]
    pairs += [p for p in (flags or []) if str(p).strip()]  # the flag comes last, so it wins
    for pair in pairs:
        step, _, provider = (s.strip().lower() for s in pair.partition("="))
        if not step or not provider:
            raise ValueError(f"--llm {pair!r}: use STEP=PROVIDER (e.g. draft=gemini)")
        if step not in STEPS:
            raise ValueError(f"--llm {pair!r}: unknown step {step!r} (steps: {', '.join(STEPS)})")
        if provider not in PROVIDERS:
            raise ValueError(
                f"--llm {pair!r}: unknown provider {provider!r} (providers: {', '.join(PROVIDERS)})"
            )
        chosen[step] = provider
    return chosen


def require(selection: dict, steps, which=None) -> None:
    """Refuse, naming step, provider and command, when a chosen CLI is not on PATH.
    Claude keeps its own existing check where it runs."""
    which = which or shutil.which
    for step in steps:
        provider = selection.get(step, DEFAULT)
        if provider != DEFAULT and not which(COMMAND[provider]):
            raise RuntimeError(
                f"--llm {step}={provider}: the {COMMAND[provider]} command is not on PATH "
                f"(sign in to {provider} on this machine first)"
            )


def _num(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _json(text: str):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _parse_claude(out: str):
    env = _json(out)
    if not isinstance(env, dict):
        return "", None, DEFAULT
    usage = {"usd": env.get("total_cost_usd"), **(env.get("usage") or {})}
    models = env.get("modelUsage")
    model = next(iter(models), DEFAULT) if isinstance(models, dict) and models else DEFAULT
    return str(env.get("result") or ""), (usage if env.get("usage") else None), model


def _parse_gemini(out: str):
    """``gemini -p --output-format json``: ``{"response": ..., "stats": {"models":
    {<model>: {"tokens": {"prompt", "candidates", "thoughts", "total", ...}}}}}``."""
    env = _json(out)
    if not isinstance(env, dict):
        return "", None, "gemini"
    text = env.get("response")
    models = (
        ((env.get("stats") or {}).get("models")) if isinstance(env.get("stats"), dict) else None
    )
    best, tin, tout, seen = "gemini", 0, 0, False
    if isinstance(models, dict):
        top = -1
        for name, block in models.items():
            tok = block.get("tokens") if isinstance(block, dict) else None
            if not isinstance(tok, dict) or _num(tok.get("prompt")) is None:
                continue
            seen = True
            used_out = (_num(tok.get("candidates")) or 0) + (_num(tok.get("thoughts")) or 0)
            tin += tok["prompt"]
            tout += used_out
            if tok["prompt"] + used_out > top:
                best, top = str(name), tok["prompt"] + used_out
    usage = {"input_tokens": tin, "output_tokens": tout} if seen else None
    return (text if isinstance(text, str) else ""), usage, best


def _parse_codex(out: str):
    """``codex exec --json``: JSON lines. The answer is the last
    ``item.completed`` whose item is an ``agent_message``; tokens are the ``usage``
    object (``input_tokens``, ``output_tokens``) of each ``turn.completed``."""
    text, model, tin, tout, seen = "", "codex", 0, 0, False
    for raw in str(out).splitlines():
        ev = _json(raw)
        if not isinstance(ev, dict):
            continue
        if isinstance(ev.get("model"), str):
            model = ev["model"]
        item = ev.get("item")
        if ev.get("type") == "item.completed" and isinstance(item, dict):
            if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                text = item["text"]
        usage = ev.get("usage")
        if ev.get("type") == "turn.completed" and isinstance(usage, dict):
            if _num(usage.get("input_tokens")) is not None:
                seen = True
                tin += usage["input_tokens"]  # cached input is already inside this figure
                tout += _num(usage.get("output_tokens")) or 0
    return text, ({"input_tokens": tin, "output_tokens": tout} if seen else None), model


def _argv_claude(prompt, images, web):
    return ["claude", "-p", prompt, "--output-format", "json"]


def _argv_gemini(prompt, images, web):
    at = "".join(f" @{p}" for p in images)  # Gemini CLI reads @path files in the prompt
    return ["gemini", "-p", prompt + at, "--output-format", "json"]


def _argv_codex(prompt, images, web):
    cmd = ["codex", *(["--search"] if web else []), "exec", "--json", "--skip-git-repo-check"]
    cmd += ["--sandbox", "read-only"]
    for p in images:
        cmd += ["-i", str(p)]
    return [*cmd, prompt]


PROVIDER_TABLE = {
    "claude": (_argv_claude, _parse_claude),
    "gemini": (_argv_gemini, _parse_gemini),
    "chatgpt": (_argv_codex, _parse_codex),
}


def run_prompt(
    step, prompt, provider, run=subprocess.run, images=(), cwd=None, web=False, timeout=900
) -> Reply:
    """One call to ``provider``'s command; the ledger line is written here. Raises
    ``RuntimeError`` on a failed call or a reply with no text."""
    argv_for, parse = PROVIDER_TABLE[provider]
    cmd = COMMAND[provider]
    if not shutil.which(cmd) and run is subprocess.run:
        raise RuntimeError(f"{step}: the {cmd} command is not on PATH")
    proc = run(
        argv_for(prompt, list(images), web),
        capture_output=True,
        text=True,
        timeout=timeout,
        **({"cwd": cwd} if cwd else {}),
    )
    text, usage, model = parse(proc.stdout)
    if usage is None:
        spend.not_counted(step, f"{provider} reported no token counts")
    else:
        spend.record_usage(step, model, usage)
    if proc.returncode != 0 or not text.strip():
        why = (proc.stderr or "").strip() or text.strip()
        raise RuntimeError(f"{cmd} failed for {step} ({proc.returncode}): {why[:300]}")
    return Reply(text.strip(), usage, model)
