"""``gomoveshift queue add``, ``queue alerts`` and ``queue check --dry-run``.

``queue add <sidecar> [--approved-in-chat E | --await-approval] [--apply]``: the hand
route for an item whose publish plan is already written (a rendered day reel, an
asset bundle): its rows and its queue-time check in one transaction. Without
``--apply`` the same thing runs on an in-memory copy of the queue and nothing is
written. A failed check exits 2 with the reason and the step that clears it.

``queue alerts [--json]``: every live queue alert, every kind of item
(``publishing/queue_time.py``): an item queued before its approval, one that failed
a queue-time check, one that missed its slot; and every red proof receipt of an item
that has posted (``receipt_red``, ``publishing/post_receipt_store.py``). Newest first.
``push`` says whether any alert can reach the phone (no notify URL is never silent).

``queue check --dry-run [--json]``: every queue-time check against every open item in
the real queue database, opened read-only, with one verdict per item. Proof on the box
that what is queued will not be held at its slot for a reason known now.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from ...publishing import queue_time
from ...publishing.queue import open_queue_db

ALERTS_SCHEMA = "gms.queue_alerts/v1"
CHECK_SCHEMA = "gms.queue_check/v1"
#: The fields of one alert in ``queue alerts --json``.
ALERT_FIELDS = (
    "kind",
    "project",
    "short_index",
    "day_link",
    "slot_at",
    "reason",
    "cause",
    "at",
    "platforms",
    "approval_source",
)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


#: A red proof receipt: one platform of an item that posted failed its read-back.
RECEIPT_RED = "receipt_red"


def receipt_alerts(conn, *, since: datetime) -> list:
    """Every red proof receipt alert raised at or after ``since``, in the same field
    shape. A receipt alert is about an item that has posted, so it is not dropped when
    the item finishes; it lives out the same ``ALERT_TTL`` instead. Empty until the
    proof receipt (``publishing/post_receipt_store.py``) is in this tree."""
    try:
        from ...publishing import post_receipt_store
    except ImportError:
        return []
    return post_receipt_store.alerts(conn, since=since)


def push_state() -> dict:
    """``{"configured": bool, "problem": str|None}``: whether alerts reach the phone at all
    (``notify.destination_problem``), in ``queue alerts`` and ``day-reels pending``."""
    from ...console.notify import destination_problem

    problem = destination_problem()
    return {"configured": problem is None, "problem": problem}


def cmd_queue_alerts(args, config) -> int:
    conn = open_queue_db(Path(config.seo.storage_path))
    try:
        queue_time.ensure_schema(conn)
        kinds = tuple(args.kind) if getattr(args, "kind", None) else None
        now = _now()
        found = list(queue_time.alerts(conn, now=now, kinds=kinds))
        if kinds is None or RECEIPT_RED in kinds:
            since = datetime.fromisoformat(now) - queue_time.ALERT_TTL
            found += receipt_alerts(conn, since=since)
        found.sort(key=lambda a: a.get("at") or "", reverse=True)
        alerts = [{k: a.get(k) for k in ALERT_FIELDS} for a in found]
    finally:
        conn.close()
    push = push_state()
    if getattr(args, "json", False):
        print(json.dumps({"schema": ALERTS_SCHEMA, "alerts": alerts, "push": push}))
        return 0
    if push["problem"]:
        print(f"QUEUE_ALERTS_NOT_PUSHED {push['problem']}")
    if not alerts:
        print("QUEUE_ALERTS none")
    for a in alerts:
        print(
            f"QUEUE_ALERT {a['kind']} {a['project']}#{a['short_index']} "
            f"slot={a['slot_at'] or '-'} approval={a['approval_source'] or 'none'}: {a['reason']}"
        )
    return 0


def cmd_queue_add(args, config) -> int:
    from ...publishing.enqueue_from_plan import (
        DeliveryPlanConflictError,
        PublishPlanSidecarError,
        enqueue_from_plan_sidecar,
    )
    from .enqueue_asset import print_checks

    conn = open_queue_db(Path(config.seo.storage_path))
    target = conn
    if not args.apply:
        target = sqlite3.connect(":memory:")
        conn.backup(target)
        target.row_factory = sqlite3.Row
    try:
        result = enqueue_from_plan_sidecar(
            target,
            Path(args.sidecar),
            route=queue_time.HAND,
            await_approval=bool(args.await_approval),
            approved_in_chat=args.approved_in_chat,
            day_public=queue_time.site_day_public,
        )
    except (
        queue_time.QueueCheckRefusedError,
        DeliveryPlanConflictError,
        PublishPlanSidecarError,
        ValueError,
    ) as exc:
        print(f"Error: {exc}")
        return 2
    finally:
        if target is not conn:
            target.close()
        conn.close()
    head = "QUEUE_ADD" if args.apply else "QUEUE_ADD DRY RUN (nothing written; --apply writes)"
    print(
        f"{head}: enqueued={result.enqueued_count} already_present={result.already_present_count}"
    )
    for _project, _index, platform, delivery_id in result.enqueued:
        print(f"  id={delivery_id} platform={platform}")
    print_checks(result.checks)
    return 0


def _read_only(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def cmd_queue_check(args, config) -> int:
    """Read-only: never writes the queue database, never records an alert."""
    if not getattr(args, "dry_run", False):
        print("Error: queue check runs only as --dry-run (read-only); nothing was checked.")
        return 2
    from .dispatch_queue import SidecarRecordLoader

    db = Path(config.seo.storage_path) / "social_queue.sqlite3"
    if not db.exists():
        print(f"Error: no queue database at {db}")
        return 1
    conn = _read_only(db)
    try:
        loader = SidecarRecordLoader(Path(config.seo.storage_path), conn=conn)
        items = queue_time.dry_run(conn, load_record=loader)
    finally:
        conn.close()
    if getattr(args, "json", False):
        print(json.dumps({"schema": CHECK_SCHEMA, "items": items}))
    else:
        for item in items:
            why = "; ".join(p["reason"] for p in item["problems"])
            print(
                f"QUEUE_CHECK {item['verdict']} {item['project']}#{item['short_index']} "
                f"({','.join(item['platforms'])}) slot={item['slot_at'] or '-'} "
                f"approval={item['approval_source'] or 'none'}" + (f": {why}" if why else "")
            )
        if not items:
            print("QUEUE_CHECK nothing open in the queue")
    return 1 if any(i["verdict"] == "refuse_on_hand_route" for i in items) else 0
