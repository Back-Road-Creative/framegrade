"""``gomoveshift queue check-place-labels``: list the queued posts the pre-upload
place-label gate would hold, and why.

Read-only. Runs the same check ``dispatch-queue`` runs right before upload
(``publishing.place_label_gate.row_place_label_check``) over every queued row, so
an operator can see what a release will hold before it drains anything. It
changes no row, raises no incident and calls no platform.
"""

from __future__ import annotations

from pathlib import Path

from ...publishing.place_label_gate import row_place_label_check
from ...publishing.queue import open_queue_db


def cmd_check_place_labels(args, config) -> int:
    from .dispatch_queue import SidecarRecordLoader

    sidecar_dir = Path(args.sidecar_dir) if args.sidecar_dir else Path(config.seo.storage_path)
    conn = open_queue_db(config.seo.storage_path)
    try:
        sql = "SELECT * FROM deliveries WHERE status='queued' AND shadow=0"
        params: tuple = ()
        if args.id is not None:
            sql += " AND id=?"
            params = (args.id,)
        rows = conn.execute(sql + " ORDER BY scheduled_at, id", params).fetchall()
        check = row_place_label_check(SidecarRecordLoader(sidecar_dir, conn=conn))
        held = 0
        for row in rows:
            problem = check(row)
            if problem is None:
                continue
            held += 1
            print(
                f"would hold delivery {row['id']} ({row['platform']}, {row['project_name']} "
                f"#{row['short_index']}, scheduled {row['scheduled_at'] or 'unscheduled'}): {problem}"
            )
    finally:
        conn.close()
    print(f"checked {len(rows)} queued row(s); {held} would be held before upload")
    return 0
