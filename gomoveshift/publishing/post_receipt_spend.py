"""The spend line on the proof receipt: what the day's model calls cost, as recorded.

It only reads the spend ledger that ``gomoveshift/spend.py`` writes (its file, its
line shape and its totals; ``GMS_SPEND_LEDGER``, else
``<seo.storage_path>/ledger/spend.jsonl``). The run id is the journal day's own name,
``journal:<trip>/day-<N>``, which journal-day records under and the receipt finds
from the item's day link.

Nothing is estimated. The line is ``Spend: `` and ``spend.summary_line`` of the run's
totals; a step the ledger marks not counted is said there. When the expected
``journal_draft`` step has no line, the line adds that it is not counted. With no
ledger file, no day link or no line for the run, it reads ``Spend: not counted``.
A run whose steps made no model call shows 0 tokens (its measured zero). The spend
never turns a receipt red.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

from .. import spend

#: The step every journal day's run records (a day built without AI records a zero).
EXPECTED_STEPS = ("journal_draft",)
NOT_COUNTED = "Spend: not counted"

_DAY_LINK = re.compile(r"/journeys/([a-z0-9-]{1,60})/#day-([0-9]{1,3})\b")


def run_id_of(day_link: Optional[str]) -> Optional[str]:
    """The day's run id from its journal link, ``journal:<trip>/day-<N>``."""
    found = _DAY_LINK.search(day_link or "")
    return f"journal:{found[1]}/day-{int(found[2])}" if found else None


def spend_for(day_link: Optional[str]) -> Dict[str, Any]:
    """The receipt's ``spend`` block: the run id, the ledger read, totals and line."""
    run_id = run_id_of(day_link)
    block: Dict[str, Any] = {
        "run_id": run_id, "ledger": None, "totals": None, "missing_steps": [],
        "line": NOT_COUNTED,
    }  # fmt: skip
    if run_id is None:
        block["why"] = "no day link, so no run id"
        return block
    try:
        path = spend.ledger_path()
        block["ledger"] = str(path)
        if not path.exists():
            block["why"] = "ledger file missing"
            return block
        lines = [line for line in spend.read(path) if line.get("run_id") == run_id]
        totals = spend.totals(run=run_id)
    except Exception as exc:  # noqa: BLE001 -- the receipt is written without its spend
        block["why"] = f"ledger unreadable: {type(exc).__name__}: {exc}"
        return block
    if not lines:
        block["why"] = "no line for this run"
        return block
    steps = {line.get("step") for line in lines}
    missing = [step for step in EXPECTED_STEPS if step not in steps]
    block.update(totals=totals, missing_steps=missing)
    block["line"] = (
        "Spend: "
        + spend.summary_line(totals)
        + "".join(f", {step} not counted (no line)" for step in missing)
    )
    return block
