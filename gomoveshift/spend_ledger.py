"""The spend ledger: one JSON line per model call, appended as the call returns.

The file is ``<seo.storage_path>/ledger/spend.jsonl`` (``GMS_SPEND_LEDGER`` names
another), next to the queue database and ``post_receipts/``, where the proof
receipt reads it (``publishing/post_receipt_spend.py``). One line::

    {"run_id": "journal:<trip>/day-<N>", "step": "journal_draft", "model": "...",
     "backend": "api", "input_tokens": 1234, "output_tokens": 567,
     "usd": 0.0123, "at": "<ISO 8601 UTC>"}

``input_tokens`` is every input token the call was billed for: the plain input plus
any prompt-cache writes and reads, which are also kept as
``cache_creation_input_tokens`` and ``cache_read_input_tokens`` when the call
reported them. A count the call did not report is null; ``usd`` is the cost the
call reported, or the cost its caller worked out from a known price, and null when
neither is known. Nothing is estimated: a null makes that call "not counted".

Recording never fails the step that made the call: a ledger that cannot be written
is logged and the step goes on.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Union

logger = logging.getLogger(__name__)

LEDGER_ENV = "GMS_SPEND_LEDGER"
LEDGER_DIRNAME = "ledger"
LEDGER_FILENAME = "spend.jsonl"
_CACHE_FIELDS = ("cache_creation_input_tokens", "cache_read_input_tokens")


def ledger_path(storage_path: Union[str, Path]) -> Path:
    """Where the spend ledger lives for this queue's storage."""
    return Path(storage_path) / LEDGER_DIRNAME / LEDGER_FILENAME


def configured_ledger(config: Any = None) -> Optional[Path]:
    """``GMS_SPEND_LEDGER``, else the ledger beside ``config.seo.storage_path``; None
    when neither is set or the storage path is relative (it would land wherever the
    command was started, where the receipt never reads)."""
    env = os.environ.get(LEDGER_ENV, "").strip()
    if env:
        return Path(env)
    storage = getattr(getattr(config, "seo", None), "storage_path", None)
    if not storage or not Path(storage).is_absolute():
        return None
    return ledger_path(storage)


def _count(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _usd(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return float(value)


def usage_line(
    run_id: str,
    step: str,
    model: Optional[str],
    usage: Optional[Mapping[str, Any]],
    cost: Any = None,
    *,
    backend: Optional[str] = None,
    now: Optional[datetime] = None,
) -> dict:
    """The ledger line for one call. ``usage`` is what the call returned
    (``input_tokens``, ``output_tokens`` and any cache counts), None when it
    returned none."""
    usage = usage or {}
    plain = _count(usage.get("input_tokens"))
    cache = {k: _count(usage[k]) for k in _CACHE_FIELDS if k in usage}
    billed_in = None
    if plain is not None and all(v is not None for v in cache.values()):
        billed_in = plain + sum(cache.values())  # type: ignore[arg-type]
    line = {
        "run_id": run_id,
        "step": step,
        "model": model,
        "backend": backend,
        "input_tokens": billed_in,
        "output_tokens": _count(usage.get("output_tokens")),
        "usd": _usd(cost),
        "at": (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat(),
    }
    line.update(cache)
    return line


def record_usage(
    run_id: Optional[str],
    step: str,
    model: Optional[str],
    usage: Optional[Mapping[str, Any]],
    cost: Any = None,
    *,
    path: Optional[Path],
    backend: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Optional[dict]:
    """Append one call's line to the ledger at ``path``; returns the line, or None when
    nothing was written (no ledger or no run id configured, or the write failed)."""
    if path is None or not run_id:
        return None
    line = usage_line(run_id, step, model, usage, cost, backend=backend, now=now)
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, sort_keys=True) + "\n")
    except OSError as exc:
        logger.warning("spend ledger %s not written (%s): %s", path, type(exc).__name__, exc)
        return None
    return line
