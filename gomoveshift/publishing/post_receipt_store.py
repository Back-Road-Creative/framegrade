"""Where the proof receipts go, when an item is due, and the alerts.

``run_due_receipts`` is the receipt step of every drain pass: each due item gets its
receipt (``post_receipt_check.build_receipt``), written as
``<storage_path>/post_receipts/<item>.json`` (``gms.post_receipt/v1``) and a short
``<item>.txt`` summary, and recorded in ``post_receipts``. Every red platform
raises one ``receipt_red`` alert at once (``post_receipt_alerts``, the field shape
of ``gomoveshift queue alerts --json``), pushed through the caller's ``send``.

Route-agnostic by design: an item is found by ``deliveries.status`` alone, so a row
made published by any route is covered. One receipt per item, never a second.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from .post_receipt import (
    _FINISHED,
    _STORY_DONE,
    ALERT_KIND,
    FIRST_COMMENT_GIVE_UP,
    LOOKBACK,
    MAX_PER_PASS,
    MAX_WAIT,
    MIN_SETTLE,
    RECEIPTS_DIRNAME,
    RETRY_DELAY_S,
    SOURCE_QUEUE,
    STORY_SETTLE,
    _effective_live,
    _iso,
    _latest_per_platform,
    _rows,
    _safe_name,
    _table_exists,
    _utc,
    item_key,
    kind_of,
)
from .post_receipt_check import build_receipt, render_summary
from .post_receipt_spend import ledger_path
from .queue import is_auth_blocked

logger = logging.getLogger(__name__)

ALERTS_SCHEMA_ID = "gms.queue_alerts/v1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS post_receipts (
    source TEXT NOT NULL,
    project_name TEXT NOT NULL,
    short_index INTEGER NOT NULL,
    item TEXT NOT NULL,
    kind TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('green', 'red')),
    receipt_json TEXT NOT NULL,
    json_path TEXT,
    summary_path TEXT,
    visual_path TEXT,
    written_at TEXT NOT NULL,
    PRIMARY KEY (source, project_name, short_index)
);
CREATE TABLE IF NOT EXISTS post_receipt_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    project_name TEXT NOT NULL,
    short_index INTEGER NOT NULL,
    platform TEXT NOT NULL,
    day_link TEXT,
    slot_at TEXT,
    reason TEXT NOT NULL,
    cause TEXT NOT NULL,
    at TEXT NOT NULL,
    pushed_at TEXT,
    UNIQUE (kind, source, project_name, short_index, platform)
);
"""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


@dataclass
class ReceiptRun:
    written: int = 0
    green: int = 0
    red: int = 0
    alerts: int = 0
    errors: List[str] = field(default_factory=list)
    lines: List[str] = field(default_factory=list)


def _comment_settled(row: Mapping[str, Any]) -> bool:
    if row["status"] != "published" or not str(row.get("first_comment_text") or "").strip():
        return True
    if row.get("first_comment_posted_at"):
        return True
    return int(row.get("first_comment_attempts") or 0) >= FIRST_COMMENT_GIVE_UP


def _stories_settled(conn, project: str, rows, story_needed: Mapping[str, bool], now) -> bool:
    """Every story the item needs has its own pass's final mark (``meta_surfaces``),
    or :data:`STORY_SETTLE` has gone by since its feed post went live (a story this
    queue keeps no mark for, such as a photo post's, is then read back as it is)."""
    marks = _table_exists(conn, "meta_surface_posts")
    for platform, needed in story_needed.items():
        row = rows.get(platform)
        if not needed or row is None or row["status"] != "published":
            continue
        mark = None
        if marks:
            mark = conn.execute(
                "SELECT state FROM meta_surface_posts WHERE content_key=? AND surface=?",
                (project, f"{platform}_story"),
            ).fetchone()
        if mark is not None and mark[0] in _STORY_DONE:
            continue
        live = _effective_live(row)
        if live is None or now - live < STORY_SETTLE:
            return False
    return True


def due_items(
    conn,
    now: datetime,
    *,
    source: str = SOURCE_QUEUE,
    story_needed_for: Optional[Callable[[str, str], Mapping[str, bool]]] = None,
    receipts_conn=None,
    limit: Optional[int] = MAX_PER_PASS,
) -> List[Tuple[str, int]]:
    """Every item with a published row and no receipt yet whose rows have all
    finished and whose follow-ups have settled (first comments, day-reel story
    marks) at least :data:`MIN_SETTLE` after its last platform went live, or that
    is :data:`MAX_WAIT` past its first platform's live time, whatever is outstanding.

    Route-agnostic by design: it reads ``deliveries.status`` only, so a row made
    published by any path (the drain, a reconcile, the already-live check, a
    photo delivery) is picked up. Oldest first, at most ``limit``, within
    :data:`LOOKBACK`."""
    since = _iso(now - LOOKBACK)
    keys = [
        (r[0], int(r[1]))
        for r in conn.execute(
            "SELECT project_name, short_index, MAX(published_at) AS newest FROM deliveries "
            "WHERE status='published' AND shadow=0 AND published_at IS NOT NULL "
            "GROUP BY project_name, short_index HAVING newest >= ? ORDER BY newest",
            (since,),
        )
    ]
    done_conn = receipts_conn if receipts_conn is not None else conn
    ensure_schema(done_conn)
    done = {
        (r[0], int(r[1]))
        for r in done_conn.execute(
            "SELECT project_name, short_index FROM post_receipts WHERE source=?", (source,)
        )
    }
    due = []
    for project, short_index in keys:
        if (project, short_index) in done:
            continue
        rows = _latest_per_platform(_rows(conn, project, short_index))
        if not rows:
            continue
        lives = [t for t in (_effective_live(r) for r in rows.values()) if t]
        if lives and now - min(lives) >= MAX_WAIT:
            due.append((project, short_index))
            continue
        if any(r["status"] not in _FINISHED for r in rows.values()):
            continue
        if lives and now - max(lives) < MIN_SETTLE:
            continue
        if not all(_comment_settled(r) for r in rows.values()):
            continue
        kind = kind_of(project, source, list(rows.values()))
        needed = story_needed_for(project, kind) if story_needed_for else {}
        if not _stories_settled(conn, project, rows, needed, now):
            continue
        due.append((project, short_index))
    return due[:limit] if limit is not None else due


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def receipts_dir(storage_path: Path) -> Path:
    return Path(storage_path) / RECEIPTS_DIRNAME


def store_receipt(conn, receipt: Mapping[str, Any], storage_path: Path) -> Dict[str, str]:
    """Write ``<item>.json`` and ``<item>.txt`` beside the queue and record the
    receipt in ``post_receipts`` (one per item: a second write of the same item
    replaces nothing). Returns the paths."""
    ensure_schema(conn)
    name = _safe_name(receipt["source"], receipt["project"], receipt["short_index"])
    folder = receipts_dir(storage_path)
    json_path = folder / f"{name}.json"
    text_path = folder / f"{name}.txt"
    _atomic_write(json_path, json.dumps(receipt, indent=2, sort_keys=True, default=str) + "\n")
    _atomic_write(text_path, render_summary(receipt))
    visual = (receipt.get("visual") or {}).get("path")
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO post_receipts (source, project_name, short_index, item, kind, "
            "verdict, receipt_json, json_path, summary_path, visual_path, written_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                receipt["source"],
                receipt["project"],
                receipt["short_index"],
                receipt["item"],
                receipt["kind"],
                receipt["verdict"],
                json.dumps(receipt, sort_keys=True, default=str),
                str(json_path),
                str(text_path),
                visual,
                receipt["checked_at"],
            ),
        )
    return {"json": str(json_path), "summary": str(text_path), "visual": visual or ""}


def raise_alerts(conn, receipt: Mapping[str, Any], now: datetime) -> List[Dict[str, Any]]:
    """One ``receipt_red`` alert per red platform (and one for a red item-wide field),
    each naming its causes. Returns the alerts newly recorded."""
    ensure_schema(conn)
    new: List[Dict[str, Any]] = []
    entries: List[Tuple[str, Optional[str], List[Mapping[str, str]]]] = []
    for platform, check in (receipt.get("platforms") or {}).items():
        if check.get("red"):
            entries.append((platform, check.get("slot_at"), check["red"]))
    if receipt.get("red"):
        entries.append(("item", receipt.get("slot_at"), receipt["red"]))
    with conn:
        for platform, slot_at, reds in entries:
            cause = ",".join(sorted({r["cause"] for r in reds}))
            reason = (f"{receipt['item']} {platform}: " + "; ".join(r["reason"] for r in reds))[
                :1000
            ]
            cursor = conn.execute(
                "INSERT OR IGNORE INTO post_receipt_alerts (kind, source, project_name, "
                "short_index, platform, day_link, slot_at, reason, cause, at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    ALERT_KIND,
                    receipt["source"],
                    receipt["project"],
                    receipt["short_index"],
                    platform,
                    receipt.get("day_link"),
                    slot_at,
                    reason,
                    cause,
                    _iso(now),
                ),
            )
            if cursor.rowcount == 1:
                new.append(_alert_dict(_alert_row(conn, cursor.lastrowid)))
    return new


def _alert_row(conn, alert_id: int):
    return conn.execute("SELECT * FROM post_receipt_alerts WHERE id=?", (alert_id,)).fetchone()


def _alert_dict(row: Mapping[str, Any]) -> Dict[str, Any]:
    """The ``queue alerts --json`` field shape, plus the receipt's own keys."""
    return {
        "kind": row["kind"],
        "project": row["project_name"],
        "short_index": row["short_index"],
        "day_link": row["day_link"],
        "slot_at": row["slot_at"],
        "reason": row["reason"],
        "cause": row["cause"],
        "at": row["at"],
        "platforms": [row["platform"]],
        "approval_source": None,
        "source": row["source"],
        "id": row["id"],
    }


def alerts(conn, *, since: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Every receipt alert raised at or after ``since`` (all of them by default),
    newest first. ``queue alerts`` lists them with every other kind of alert."""
    ensure_schema(conn)
    rows = conn.execute("SELECT * FROM post_receipt_alerts ORDER BY at DESC, id DESC").fetchall()
    return [_alert_dict(r) for r in rows if since is None or (_utc(r["at"]) or since) >= since]


def push_alerts(conn, send: Callable[[Dict[str, Any]], bool], now: datetime) -> int:
    """Push every alert the phone has not had through ``send(alert) -> delivered``;
    one that did not go out stays due for the next pass."""
    ensure_schema(conn)
    sent = 0
    for row in conn.execute(
        "SELECT * FROM post_receipt_alerts WHERE pushed_at IS NULL ORDER BY id"
    ).fetchall():
        alert = _alert_dict(row)
        if send(alert):
            with conn:
                conn.execute(
                    "UPDATE post_receipt_alerts SET pushed_at=? WHERE id=? AND pushed_at IS NULL",
                    (_iso(now), alert["id"]),
                )
            sent += 1
    return sent


def run_due_receipts(
    conn,
    *,
    storage_path: Path,
    readers: Mapping[str, Any],
    now: Optional[datetime] = None,
    source: str = SOURCE_QUEUE,
    source_conn=None,
    story_needed_for: Optional[Callable[[str, str], Mapping[str, bool]]] = None,
    visual: Optional[Callable[..., Dict[str, Any]]] = None,
    sleep: Callable[[float], None] = time.sleep,
    retry_delay: float = RETRY_DELAY_S,
    send: Optional[Callable[[Dict[str, Any]], bool]] = None,
) -> ReceiptRun:
    """Write the receipt of every due item and raise its alerts at once.

    ``conn`` is this queue's database (receipts and alerts are recorded there);
    ``source_conn`` the database the items are read from when it is another one
    (the photo-post spool, opened read-only). Never raises for one item: its
    error is recorded and the next item goes on."""
    now = now or datetime.now(timezone.utc)
    items_conn = source_conn if source_conn is not None else conn
    ensure_schema(conn)
    result = ReceiptRun()
    for project, short_index in due_items(
        items_conn, now, source=source, story_needed_for=story_needed_for, receipts_conn=conn
    ):
        key = item_key(project, short_index)
        try:
            name = _safe_name(source, project, short_index)
            receipt = build_receipt(
                items_conn, project, short_index, readers=readers, now=now, source=source,
                story_needed_for=story_needed_for, visual=visual,
                visual_path=receipts_dir(storage_path) / f"{name}.png", sleep=sleep,
                retry_delay=retry_delay, spend_ledger=ledger_path(storage_path),
            )  # fmt: skip
            store_receipt(conn, receipt, storage_path)
            new = raise_alerts(conn, receipt, now)
        except Exception as exc:  # noqa: BLE001 -- one item never stops the others
            cause = "access token refused" if is_auth_blocked(exc) else type(exc).__name__
            result.errors.append(f"receipt {key}: not written ({cause}: {exc})")
            continue
        result.written += 1
        result.alerts += len(new)
        if receipt["verdict"] == "red":
            result.red += 1
        else:
            result.green += 1
        result.lines.append(render_summary(receipt).rstrip("\n"))
    if send is not None:
        _push_due(conn, send, now, result)
    return result


def _push_due(conn, send, now: datetime, result: ReceiptRun) -> None:
    """Push the alerts not yet pushed; a failure leaves them due for the next pass."""
    try:
        push_alerts(conn, send, now)
    except Exception as exc:  # noqa: BLE001 -- the alert stays due for the next pass
        result.errors.append(f"receipt alerts: push failed ({type(exc).__name__}: {exc})")


# --- reading stored receipts --------------------------------------------------------


def stored(conn, item: Optional[str] = None, *, latest: bool = False) -> List[Dict[str, Any]]:
    """Stored receipts: the latest one, or those matching ``item`` (``project#N``,
    or a bare project for all its items)."""
    ensure_schema(conn)
    if latest:
        found = conn.execute(
            "SELECT receipt_json FROM post_receipts ORDER BY written_at DESC, rowid DESC LIMIT 1"
        ).fetchall()
    else:
        project, _, index = (item or "").partition("#")
        if index:
            if not index.isdigit():
                raise ValueError(f"{item!r}: the part after # must be the short index")
            found = conn.execute(
                "SELECT receipt_json FROM post_receipts WHERE project_name=? AND short_index=? "
                "ORDER BY written_at DESC",
                (project, int(index)),
            ).fetchall()
        else:
            found = conn.execute(
                "SELECT receipt_json FROM post_receipts WHERE project_name=? "
                "ORDER BY short_index, written_at DESC",
                (project,),
            ).fetchall()
    return [json.loads(r[0]) for r in found]
