"""The spend ledger: every model call's tokens and cost, per run.

One JSON line per call in ``<seo.storage_path>/ledger/spend.jsonl``, next to the
queue database and ``post_receipts/`` (``GMS_SPEND_LEDGER`` overrides it). The
proof receipt reads the same file (``publishing/post_receipt_spend.py``). Each
line carries a ``run_id``: inside :func:`run_scope` (journal-day sets it to the
journal day's own name, ``journal:<trip>/day-<N>``, which the receipt finds from
the day link), else ``GMS_RUN_ID``. A step whose tokens can't be measured is
written with :func:`not_counted`, never estimated. ``usd`` is the figure ``claude -p`` reports for the call; on a
Max plan it is a usage gauge, not a bill. A failed ledger write is logged and
never stops a post. ``gomoveshift spend`` prints the totals.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

LEDGER_ENV = "GMS_SPEND_LEDGER"
RUN_ENV = "GMS_RUN_ID"
SCHEMA_ID = "gms.spend_ledger/v1"
NO_MODEL = "none"  # the model name of a measured zero (journal-day --ai none)
_RUN: contextvars.ContextVar[str | None] = contextvars.ContextVar("gms_spend_run", default=None)
_INPUT_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def ledger_path() -> Path:
    raw = os.environ.get(LEDGER_ENV, "").strip()
    if raw:
        return Path(raw).expanduser()
    from .config import get_config  # lazy: config is heavy and only needed here

    return Path(get_config().seo.storage_path) / "ledger" / "spend.jsonl"


@contextlib.contextmanager
def run_scope(run_id: str):
    """Every call recorded inside carries ``run_id``."""
    token = _RUN.set(run_id)
    try:
        yield
    finally:
        _RUN.reset(token)


def current_run() -> str | None:
    return _RUN.get() or os.environ.get(RUN_ENV, "").strip() or None


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _append(line: dict) -> None:
    line = {"schema": SCHEMA_ID, "run_id": current_run(), "at": _now(), **line}
    try:
        path = ledger_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except Exception as exc:  # the ledger never stops a post, whatever breaks
        logger.warning("spend ledger not written (%s): %s", exc, line)


def _int(v) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def record_usage(step: str, model: str, usage: dict | None) -> None:
    """Record one model call. ``usage`` is a ``claude -p`` usage block (or the
    SDK's), optionally with ``usd``; cache tokens count as input."""
    usage = usage or {}
    usd = usage.get("usd", usage.get("total_cost_usd"))
    _append(
        {
            "step": step,
            "model": model,
            "counted": True,
            "input_tokens": sum(_int(usage.get(k)) for k in _INPUT_KEYS),
            "output_tokens": _int(usage.get("output_tokens")),
            "usd": usd if isinstance(usd, (int, float)) and not isinstance(usd, bool) else None,
        }
    )


def not_counted(step: str, why: str) -> None:
    """Record a step whose tokens can't be measured. No number is guessed."""
    _append({"step": step, "counted": False, "why": why})


def read(path: Path | None = None) -> list[dict]:
    path = path or ledger_path()
    if not path.exists():
        return []
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        try:
            line = json.loads(raw)
        except ValueError:
            continue
        if isinstance(line, dict):
            out.append(line)
    return out


def totals(run: str | None = None, day: str | None = None, month: str | None = None) -> dict:
    """Sum the ledger for one run, one UTC day (YYYY-MM-DD) or month (YYYY-MM).
    ``calls`` counts model calls that ran: the email kick-off's gate refuses a
    journal day's preview while its run shows 0, since JP's rule is that every
    journal day gets the language cleanup."""
    t = {
        "input_tokens": 0,
        "output_tokens": 0,
        "usd": 0.0,
        "calls": 0,
        "unpriced": 0,
        "not_counted": 0,
    }
    for line in read():
        at = str(line.get("at", ""))
        if run is not None and line.get("run_id") != run:
            continue
        if day is not None and not at.startswith(day):
            continue
        if month is not None and not at.startswith(month):
            continue
        if not line.get("counted"):
            t["not_counted"] += 1
            continue
        if line.get("model") == NO_MODEL:
            continue  # a measured zero: no model ran, so no call and no tokens
        t["calls"] += 1
        t["input_tokens"] += _int(line.get("input_tokens"))
        t["output_tokens"] += _int(line.get("output_tokens"))
        usd = line.get("usd")
        if isinstance(usd, (int, float)) and not isinstance(usd, bool):
            t["usd"] += usd
        else:
            t["unpriced"] += 1
    t["usd"] = round(t["usd"], 5)
    return t


def _n(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def summary_line(t: dict) -> str:
    """One plain line for the preview email, the receipt and the morning report."""
    tokens = t["input_tokens"] + t["output_tokens"]
    text = (
        f"{tokens:,} tokens ({t['input_tokens']:,} in, {t['output_tokens']:,} out) "
        f"over {_n(t['calls'], 'model call')}, ${t['usd']:.4f} as Claude reports it"
    )
    if t["unpriced"]:
        text += f", {_n(t['unpriced'], 'call')} with no price"
    if t["not_counted"]:
        text += f", {_n(t['not_counted'], 'step')} not counted"
    return text
