"""One model call through the vendor's own signed-in command line, per step.

Each model step (``research``, ``draft``, ``captions``) runs on Claude by default;
``--llm STEP=PROVIDER`` (journal-day) or ``GMS_LLM`` (``step=provider`` pairs, comma
separated; the flag wins) picks ``gemini``, ``chatgpt`` or ``antigravity`` instead. Providers are only
the vendors' first-party commands, signed in on this machine: ``claude`` (Claude
Code), ``gemini`` (Gemini CLI), ``codex`` (ChatGPT's Codex CLI) and ``agy``
(Google Antigravity). No API key, SDK
or HTTP call, and no key variable is read.

Every call lands in the spend ledger (:mod:`gomoveshift.spend`): the counts when the
reply carries them, else ``not_counted``. A count is never estimated.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import NamedTuple

from . import spend

log = logging.getLogger(__name__)

AGY_MODEL_ENV = "GMS_AGY_MODEL"
AGY_MODEL = "gemini-4-hydrogen-high"
# Antigravity's paid paths: a key or Google Cloud login in the environment would move a call
# off the plan onto billing. Dropped from every agy child process (agy_env), not by callers.
_AGY_DROP = frozenset(
    {
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "AGY_ADC_AUTH",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "GOOGLE_CLOUD_PROJECT",
        "GOOGLE_GEMINI_BASE_URL",
    }
)
_AGY_DROP_PREFIX = ("GOOGLE_GENAI_", "GOOGLE_CLOUD_", "CLOUDSDK_")
# Probed live (agy 1.5.30): no permissions deny form stops its web search (search_web), so the
# lock below is the shell only and `web` does not change it.
_AGY_SETTINGS = {"useG1Credits": False, "permissions": {"deny": ["command(*)"]}}

ENV = "GMS_LLM"
STEPS = ("research", "draft", "captions")
PROVIDERS = ("claude", "gemini", "chatgpt", "antigravity")
DEFAULT = "claude"
COMMAND = {"claude": "claude", "gemini": "gemini", "chatgpt": "codex", "antigravity": "agy"}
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


class OutputShapeError(ValueError):
    """A CLI reply that is not the shape its parser expects (never read as empty or zero)."""


def _parse_gemini(out: str):
    """``gemini -p --output-format json`` (``gemini --help`` lists ``-o, --output-format``
    with choices text, json, stream-json): ``{"response": ..., "stats": {"models":
    {<model>: {"tokens": {"prompt", "candidates", "thoughts", "total", ...}}}}}``.
    The reply text is required, else ``OutputShapeError``; a model block without integer
    ``prompt`` and ``candidates`` counts is skipped, and with none left the tokens are
    unknown (``None``), never zero."""
    env = _json(out)
    if not isinstance(env, dict) or not isinstance(env.get("response"), str):
        raise OutputShapeError(
            "gemini: output is not the expected JSON object with a 'response' text"
        )
    stats = env.get("stats")
    models = stats.get("models") if isinstance(stats, dict) else None
    best, tin, tout, seen = "gemini", 0, 0, False
    if isinstance(models, dict):
        top = -1
        for name, block in models.items():
            tok = block.get("tokens") if isinstance(block, dict) else None
            if not isinstance(tok, dict):
                continue
            prompt_n, cand = _num(tok.get("prompt")), _num(tok.get("candidates"))
            think = tok.get("thoughts")
            if prompt_n is None or cand is None or (think is not None and _num(think) is None):
                continue
            seen = True
            used_out = cand + (think or 0)
            tin += prompt_n
            tout += used_out
            if prompt_n + used_out > top:
                best, top = str(name), prompt_n + used_out
    usage = {"input_tokens": tin, "output_tokens": tout} if seen else None
    return env["response"], usage, best


def _parse_codex(out: str):
    """``codex exec --json`` (``codex exec --help``: ``--json`` prints events to stdout
    as JSONL): the answer is the last ``item.completed`` whose item is an
    ``agent_message``; no such event raises ``OutputShapeError``. Tokens are the ``usage``
    object (integer ``input_tokens`` and ``output_tokens``) of each ``turn.completed``;
    a turn without both leaves the tokens unknown (``None``), never zero."""
    text, model, tin, tout, seen, bad = None, "codex", 0, 0, False, False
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
        if ev.get("type") == "turn.completed":
            n_in = _num(usage.get("input_tokens")) if isinstance(usage, dict) else None
            n_out = _num(usage.get("output_tokens")) if isinstance(usage, dict) else None
            if n_in is None or n_out is None:
                bad = True
                continue
            seen = True
            tin += n_in  # cached input is already inside this figure
            tout += n_out
    if text is None:
        raise OutputShapeError("chatgpt (codex): no agent_message event in the --json output")
    return text, ({"input_tokens": tin, "output_tokens": tout} if seen and not bad else None), model


def _last_answer(text: str) -> str:
    """The last of several JSON objects sent back to back (agy 1.5.30 can repeat its
    answer, 2026-12-12); any other reply unchanged."""
    dec, i, last, n = json.JSONDecoder(), 0, None, 0
    while True:
        while i < len(text) and text[i].isspace():
            i += 1
        if i == len(text):
            return text[last[0] : last[1]] if n > 1 else text
        try:
            value, end = dec.raw_decode(text, i)
        except ValueError:
            return text
        if not isinstance(value, dict):
            return text
        last, n, i = (i, end), n + 1, end


def _parse_agy(out: str):
    """``agy --print --output-format json`` (agy 1.1.12, probed 2026-12-11): one object
    ``{"status": "SUCCESS"|"ERROR", "response", "error", "usage": {"input_tokens",
    "output_tokens", "thinking_tokens", ...}}``. A status other than SUCCESS raises with
    its ``error`` text; tokens without integer input and output counts are unknown
    (``None``), never zero. Thinking tokens count as output, as Gemini's do. The model is the
    pinned id (``GMS_AGY_MODEL``), and the usage carries ``"plan": "antigravity"`` (a plan
    call, not billed per token)."""
    env = _json(out)
    if not isinstance(env, dict) or not isinstance(env.get("response"), str):
        raise OutputShapeError("antigravity: output is not the expected JSON object")
    if env.get("status") != "SUCCESS":
        raise OutputShapeError(f"antigravity: {env.get('error') or env.get('status')}")
    use = env.get("usage") if isinstance(env.get("usage"), dict) else {}
    n_in, n_out = _num(use.get("input_tokens")), _num(use.get("output_tokens"))
    think = _num(use.get("thinking_tokens")) or 0
    usage = None if n_in is None or n_out is None else {
        "input_tokens": n_in, "output_tokens": n_out + think, "plan": "antigravity"}  # fmt: skip
    model = os.environ.get(AGY_MODEL_ENV, "").strip() or AGY_MODEL
    return _last_answer(env["response"]), usage, model


def agy_env(base=None) -> dict:
    """The environment for an agy child process, without the variables that would switch
    it to a paid billing path."""
    env = os.environ if base is None else base
    return {
        k: v for k, v in env.items() if k not in _AGY_DROP and not k.startswith(_AGY_DROP_PREFIX)
    }


def _argv_claude(prompt, images, web, schema=None, timeout=900):
    return ["claude", "-p", prompt, "--output-format", "json"]


def _argv_gemini(prompt, images, web, schema=None, timeout=900):
    at = "".join(f" @{p}" for p in images)  # Gemini CLI reads @path files in the prompt
    return ["gemini", "-p", prompt + at, "--output-format", "json"]


def _argv_codex(prompt, images, web, schema=None, timeout=900):
    cmd = ["codex", *(["--search"] if web else []), "exec", "--json", "--skip-git-repo-check"]
    cmd += ["--sandbox", "read-only"]
    for p in images:
        cmd += ["-i", str(p)]
    return [*cmd, prompt]


def _print_timeout(timeout) -> int:
    """Seconds for agy's own limit: always under the subprocess timeout, so agy ends its
    run and answers before ``subprocess`` kills it (90% under 300 s, else 30 s less)."""
    t = int(timeout)
    return max(int(t * 0.9) if t < 300 else t - 30, 1)


def _argv_agy(prompt, images, web, schema=None, timeout=900):
    """No ``--mode`` (plan mode answers with a plan and questions), the answer format when
    given, a pinned model, and a settings lock: no paid credits, no shell commands."""
    dirs = dict.fromkeys(str(Path(p).parent) for p in images)
    seen = "".join(f"\nImage: {p}" for p in images)
    model = os.environ.get(AGY_MODEL_ENV, "").strip() or AGY_MODEL
    cmd = ["agy", "--print", prompt + seen, "--output-format", "json", "--model", model]
    if schema is not None:
        cmd += ["--json-schema", json.dumps(schema)]
    cmd += ["--settings", json.dumps(_AGY_SETTINGS)]
    for d in dirs:
        cmd += ["--add-dir", d]
    return [*cmd, "--print-timeout", f"{_print_timeout(timeout)}s"]


def _agy_clean(run, conversation_id, env) -> None:
    """Delete this call's conversation (``-y`` goes before the id: agy reads flags only
    there). A failure is logged, never raised."""
    try:
        done = run(
            ["agy", "conversations", "clean", "-y", conversation_id],
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        if done.returncode != 0:
            log.warning(
                "antigravity: could not delete conversation %s: %s",
                conversation_id,
                (done.stderr or done.stdout or "").strip()[:200],
            )
    except Exception as exc:  # noqa: BLE001 - cleanup must never fail the call
        log.warning("antigravity: could not delete conversation %s: %s", conversation_id, exc)


PROVIDER_TABLE = {
    "claude": (_argv_claude, _parse_claude),
    "gemini": (_argv_gemini, _parse_gemini),
    "chatgpt": (_argv_codex, _parse_codex),
    "antigravity": (_argv_agy, _parse_agy),
}


def run_prompt(
    step, prompt, provider, run=subprocess.run, images=(), cwd=None, web=False, timeout=900,
    schema=None,
) -> Reply:  # fmt: skip
    """One call to ``provider``'s command; the ledger line is written here. Raises
    ``RuntimeError`` on a failed call or a reply with no text."""
    argv_for, parse = PROVIDER_TABLE[provider]
    cmd = COMMAND[provider]
    if not shutil.which(cmd) and run is subprocess.run:
        raise RuntimeError(f"{step}: the {cmd} command is not on PATH")
    extra = {}
    if provider == "antigravity":  # no stdin to wait on; no paid-path variables
        extra = {"stdin": subprocess.DEVNULL, "env": agy_env()}
    proc = run(
        argv_for(prompt, list(images), web, schema, timeout),
        capture_output=True,
        text=True,
        timeout=timeout,
        **({"cwd": cwd} if cwd else {}),
        **extra,
    )
    if provider == "antigravity":
        env_out = _json(proc.stdout)
        cid = env_out.get("conversation_id") if isinstance(env_out, dict) else None
        if isinstance(cid, str) and cid.strip():  # no id, no clean: never an unscoped one
            _agy_clean(run, cid.strip(), extra["env"])
    try:
        text, usage, model = parse(proc.stdout)
    except OutputShapeError as exc:
        if proc.returncode != 0:  # the CLI's own failure is the better message
            spend.not_counted(step, f"{provider} call failed (exit {proc.returncode})")
            raise RuntimeError(
                f"{cmd} failed for {step} ({proc.returncode}): {(proc.stderr or str(exc))[:300]}"
            ) from exc
        spend.not_counted(step, f"{provider} reply shape not recognised")
        raise RuntimeError(f"{step}: {exc}") from exc
    if usage is None:
        spend.not_counted(step, f"{provider} reported no token counts")
    else:
        spend.record_usage(step, model, usage)
    if proc.returncode != 0 or not text.strip():
        why = (proc.stderr or "").strip() or text.strip()
        raise RuntimeError(f"{cmd} failed for {step} ({proc.returncode}): {why[:300]}")
    return Reply(text.strip(), usage, model)
