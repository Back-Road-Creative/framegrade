"""The drain's heartbeat: proof that ``dispatch-queue --apply`` is still running.

A missed slot used to be noticed only by ``notify.check_missed_slots``, which runs
INSIDE the drain: when the drain's cron stopped, nothing noticed the slots it then
missed. Each ``dispatch-queue --apply`` pass now writes
``<seo.storage_path>/dispatch_heartbeat.json`` (next to the queue database), and
``health check`` (its own hourly cron) raises ``dispatch_stalled`` when the
heartbeat is old, or was never written, while a post is due: before the slot when
the drain stopped an hour or more ahead of it.

The file is the contract for anything else that watches the drain (the workspaces
side reads it): ``{"schema", "started_at", "finished_at", "rc", "pid", "version",
"summary"}``, times in UTC ISO-8601. ``gomoveshift queue heartbeat --json`` prints it
with its age and whether it is stale.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

HEARTBEAT_NAME = "dispatch_heartbeat.json"
SCHEMA = "gms.dispatch_heartbeat/v1"
#: The drain runs hourly: one pass missed plus the drain's own run time.
STALE_AFTER = timedelta(minutes=90)
#: A post due this soon (or overdue and still waiting) makes a stale heartbeat an alarm.
DUE_WITHIN = timedelta(hours=6)
#: An overdue row older than this is another rule's (missed slot, queue stalled), not this one's.
OVERDUE_WITHIN = timedelta(hours=24)


def heartbeat_path(storage_path: Any) -> Path:
    return Path(storage_path) / HEARTBEAT_NAME


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def write_heartbeat(
    storage_path: Any,
    *,
    started_at: datetime,
    finished_at: datetime,
    rc: int,
    summary: str = "",
) -> Path:
    """Write the pass's heartbeat atomically (a reader never sees half a file)."""
    from .. import __version__

    path = heartbeat_path(storage_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema": SCHEMA,
        "started_at": _iso(started_at),
        "finished_at": _iso(finished_at),
        "rc": int(rc),
        "pid": os.getpid(),
        "version": __version__,
        "summary": summary.strip()[:500],
    }
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(doc, stream, indent=2, sort_keys=True)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return path


def read_heartbeat(storage_path: Any) -> Optional[Dict[str, Any]]:
    """The last pass's heartbeat, or None when none was written or it can't be read."""
    try:
        doc = json.loads(heartbeat_path(storage_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _when(text: Any) -> Optional[datetime]:
    if not isinstance(text, str) or not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def status(storage_path: Any, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The heartbeat with its age and staleness, for ``queue heartbeat`` and watchers."""
    now = now or datetime.now(timezone.utc)
    doc = read_heartbeat(storage_path)
    last = _when((doc or {}).get("finished_at"))
    age = (now - last) if last else None
    return {
        "path": str(heartbeat_path(storage_path)),
        "heartbeat": doc,
        "age_seconds": int(age.total_seconds()) if age is not None else None,
        "stale": last is None or age > STALE_AFTER,
        "stale_after_seconds": int(STALE_AFTER.total_seconds()),
    }


def due_rows(storage_path: Any, now: datetime) -> List[Dict[str, Any]]:
    """Non-terminal, non-shadow deliveries due within ``DUE_WITHIN`` (or overdue by less
    than ``OVERDUE_WITHIN``), read-only. Empty when the queue does not exist."""
    from .queue import TERMINAL_STATUSES

    db = Path(storage_path) / "social_queue.sqlite3"
    if not db.is_file():
        return []
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    marks = ",".join("?" * len(TERMINAL_STATUSES))  # placeholders only, never values
    sql = (
        f"SELECT id, project_name, platform, status, scheduled_at FROM deliveries "  # noqa: S608
        f"WHERE shadow=0 AND status NOT IN ({marks})"
    )
    try:
        rows = [dict(r) for r in conn.execute(sql, TERMINAL_STATUSES)]
    finally:
        conn.close()
    due = []
    for row in rows:
        slot = _when(row.get("scheduled_at"))
        if slot is not None and now - OVERDUE_WITHIN <= slot <= now + DUE_WITHIN:
            due.append(row)
    return sorted(due, key=lambda r: r["scheduled_at"])


def stalled_finding(storage_path: Any, now: datetime) -> Optional[Dict[str, Any]]:
    """``{"detail", "last_pass_at", "next_slot", "due"}`` when the drain looks stopped
    while a post is due; None when it ran recently or nothing is due."""
    beat = status(storage_path, now)
    if not beat["stale"]:
        return None
    due = due_rows(storage_path, now)
    if not due:
        return None
    last = (beat["heartbeat"] or {}).get("finished_at")
    first = due[0]
    since = f"has not run since {last}" if last else "has never recorded a pass"
    detail = (
        f"The publishing drain (dispatch-queue --apply) {since}, and {len(due)} post(s) are "
        f"due, the first {first['platform']} {first['project_name']} at {first['scheduled_at']}. "
        "Nothing posts until the drain runs again: check the posting machine's drain cron."
    )
    return {"detail": detail, "last_pass_at": last or "", "next_slot": first["scheduled_at"],
            "due": len(due)}  # fmt: skip
