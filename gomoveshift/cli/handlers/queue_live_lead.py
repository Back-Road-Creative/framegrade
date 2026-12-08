"""``gomoveshift queue live-lead-worklist``: a ``retitle_apply`` worklist for the reels
already live with a title that names only a place.

Read-only on the queue and the sidecars; writes only the CSV at ``--out``. It calls no
platform: ``tools/retitle_apply.py`` makes the audited live change (snapshot, read-back,
revert CSV, plan-title sync). See ``publishing.lead_repair.live_lead_worklist``.
"""

from __future__ import annotations

import csv
import json
import sqlite3
import sys
from pathlib import Path

_SERVICE_ROOT = Path(__file__).resolve().parents[3]


def _fieldnames():
    if str(_SERVICE_ROOT) not in sys.path:
        sys.path.insert(0, str(_SERVICE_ROOT))
    from tools.retitle_worklist import FIELDNAMES

    return FIELDNAMES


def cmd_live_lead_worklist(args, config) -> int:
    from ...publishing.lead_repair import live_lead_worklist

    notes = None
    if args.notes:
        try:
            notes = json.loads(Path(args.notes).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"Error: can't read --notes {args.notes}: {exc}", file=sys.stderr)
            return 2
        if not isinstance(notes, dict):
            print(
                "Error: --notes must be a JSON object {content key: [note, ...]}", file=sys.stderr
            )
            return 2
    db = Path(config.seo.storage_path) / "social_queue.sqlite3"
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        report = live_lead_worklist(conn, notes=notes)
    finally:
        conn.close()
    out = Path(args.out)
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_fieldnames())
        writer.writeheader()
        writer.writerows(report.rows)
    print(
        f"{len(report.rows)} retitle row(s) written to {out}; {len(report.unfixable)} "
        f"unfixable; {len(report.instagram)} Instagram caption(s) not editable"
    )
    for item in report.unfixable:
        print(f"unfixable: {item.where}: {item.reason}")
    for item in report.instagram:
        print(f"{item.reason}: {item.where}")
    return 0
