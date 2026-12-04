"""The spend line on the proof receipt: what the day's model calls cost, as recorded.

It only reads. The ledger is ``<seo.storage_path>/ledger/spend.jsonl``, next to the
queue database and ``post_receipts/``: one JSON object per line, one line per
model call, appended by whatever made the call::

    {"run_id": "journal:<trip>/day-<N>", "step": "journal_draft",
     "model": "...", "input_tokens": 1234, "output_tokens": 567,
     "usd": 0.0123, "at": "<ISO 8601 UTC>"}

``usd`` is null when the call's price is unknown; a token count is null when the
call returned no usage. The run id is the journal day's own name
(``journal_day.build.journal_use``: ``journal:<trip>/day-<N>``), so the kick-off
and the receipt key the same run; the receipt finds it from the item's day link.

Nothing is estimated. A call recorded without tokens or a price, and every step of
:data:`EXPECTED_STEPS` with no line at all, is "not counted", and the line says so:
``Spend: 12,345 tokens, $0.0123, plus 1 step not counted (journal_draft)``. With no
ledger file, no run id, or nothing measured, the line reads ``Spend: not counted``.
The spend never turns a receipt red.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

SPEND_SCHEMA_ID = "gms.spend_ledger/v1"
LEDGER_DIRNAME = "ledger"
LEDGER_FILENAME = "spend.jsonl"
#: The steps a day's run always records, from kick-off to the end of posting, by the
#: ``step`` name their ledger line carries: the journal day's draft
#: (``journal_day/ai.py``; a day built without AI records a zero line). Any other
#: step recorded under the run is summed the same way.
EXPECTED_STEPS = ("journal_draft",)
NOT_COUNTED = "Spend: not counted"

_DAY_LINK = re.compile(r"/journeys/([a-z0-9-]{1,60})/#day-([0-9]{1,3})\b")


def ledger_path(storage_path: Path) -> Path:
    """Where the spend ledger lives for this queue's storage."""
    return Path(storage_path) / LEDGER_DIRNAME / LEDGER_FILENAME


def run_id_of(day_link: Optional[str]) -> Optional[str]:
    """The day's run id from its journal link, ``journal:<trip>/day-<N>``."""
    found = _DAY_LINK.search(day_link or "")
    return f"journal:{found[1]}/day-{int(found[2])}" if found else None


def _count(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _usd(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return float(value)


def read_run(path: Path, run_id: str) -> List[Dict[str, Any]]:
    """The ledger lines of ``run_id``, in file order. A line that is not a JSON object
    is skipped; its run cannot be known."""
    lines = []
    with open(path, encoding="utf-8") as handle:
        for raw in handle:
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict) and line.get("run_id") == run_id:
                lines.append(line)
    return lines


def summarize(lines: List[Dict[str, Any]], expected=EXPECTED_STEPS) -> Dict[str, Any]:
    """Totals over the measured calls, and every step that is not counted."""
    tokens = 0
    usd = 0.0
    counted = 0
    not_counted: List[str] = []
    seen = set()
    for line in lines:
        step = str(line.get("step") or "unnamed step")
        seen.add(step)
        inp, out, cost = (
            _count(line.get("input_tokens")),
            _count(line.get("output_tokens")),
            _usd(line.get("usd")),
        )
        if inp is None or out is None or cost is None:
            not_counted.append(step)
            continue
        tokens += inp + out
        usd += cost
        counted += 1
    not_counted += [step for step in expected if step not in seen]
    return {
        "calls_counted": counted,
        "tokens": tokens if counted else None,
        "usd": round(usd, 6) if counted else None,
        "not_counted": not_counted,
    }


def spend_line(totals: Optional[Dict[str, Any]]) -> str:
    """The receipt's one spend line."""
    if not totals or not totals.get("calls_counted"):
        missing = (totals or {}).get("not_counted") or []
        return f"{NOT_COUNTED} ({', '.join(missing)})" if missing else NOT_COUNTED
    line = f"Spend: {totals['tokens']:,} tokens, ${totals['usd']:.4f}"
    missing = totals.get("not_counted") or []
    if missing:
        plural = "step" if len(missing) == 1 else "steps"
        line += f", plus {len(missing)} {plural} not counted ({', '.join(missing)})"
    return line


def spend_for(path: Optional[Path], day_link: Optional[str]) -> Dict[str, Any]:
    """The receipt's ``spend`` block: the run id, the ledger read, totals and line."""
    run_id = run_id_of(day_link)
    block: Dict[str, Any] = {
        "schema": SPEND_SCHEMA_ID,
        "ledger": str(path) if path else None,
        "run_id": run_id,
        "totals": None,
        "line": NOT_COUNTED,
    }
    if path is None or run_id is None:
        block["why"] = "no ledger" if path is None else "no day link, so no run id"
        return block
    try:
        lines = read_run(Path(path), run_id)
    except FileNotFoundError:
        block["why"] = "ledger file missing"
        return block
    except OSError as exc:
        block["why"] = f"ledger unreadable: {type(exc).__name__}: {exc}"
        return block
    block["totals"] = summarize(lines)
    block["line"] = spend_line(block["totals"])
    return block
