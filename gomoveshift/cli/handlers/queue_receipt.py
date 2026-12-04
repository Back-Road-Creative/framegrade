"""``gomoveshift queue receipt`` and ``queue receipt-check``, and the receipt step of ``dispatch-queue --apply`` (:func:`run_post_receipts`).

``queue receipt <item|--latest> [--json]``: the stored proof receipt of an item
(``<project>#<short index>``, or a project with one item), as the pipeline wrote it
after the item posted (``publishing/post_receipt.py``).

``queue receipt-check <item> [--json] [--photo-post]``: the same receipt read back
again now, read-only: the queue is opened read-only, nothing is stored, no alert is
raised, and the overlay check is drawn into a temporary folder. Exit 0 when green,
1 when red.

A red receipt raises a ``receipt_red`` alert per red platform, pushed to the phone at
once through the notify outbox (``post_receipt_red``).
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

from ...console import notify
from ...publishing import post_receipt, post_receipt_check, post_receipt_store
from ...publishing.post_receipt_spend import ledger_path
from ...publishing.queue import is_auth_blocked, open_queue_db

logger = logging.getLogger(__name__)

#: The photo post's spool (the media bridge's own queue): ``day_reel_schedule``'s setting.
PHOTO_POST_QUEUE_ENV = "GMS_PHOTO_POST_QUEUE_DB"
NOTIFY_EVENT = "post_receipt_red"
NOTIFY_BUCKET = "post_receipt"
RECEIPT_ACTIONS = ("receipt", "receipt-check")


def story_needs(project: str, kind: str, surfaces=None) -> Dict[str, bool]:
    """Which Meta stories the item must have: the brand's ``surfaces:`` for a day
    reel (``reel``) or a photo post (``photo``); a Short gets none from this pipeline.
    An unreadable brand file falls back to the defaults, and says so in the log."""
    from ...publishing import meta_surfaces

    content = {"day_reel": "reel", "photo_post": "photo"}.get(kind)
    if content is None:
        return {}
    if surfaces is None:
        try:
            surfaces = meta_surfaces.brand_surfaces()
        except Exception as exc:  # noqa: BLE001 -- the defaults still say which stories
            logger.warning("post receipt: brand surfaces unreadable (%s); using defaults", exc)
            surfaces = meta_surfaces.parse_surfaces(None)
    chosen = surfaces.get(content) or {}
    return {p: meta_surfaces.STORY[p] in chosen for p in ("facebook", "instagram")}


class _LazyReaders(Mapping):
    """The platform readers, built (credentials decrypted) on first use only, so a
    pass with nothing due never loads a credential."""

    def __init__(self, config):
        self._config = config
        self._built: Optional[Dict[str, Any]] = None

    def _readers(self) -> Dict[str, Any]:
        if self._built is None:
            from ...publishing.post_receipt_readers import build_readers

            self._built = build_readers(self._config)
        return self._built

    def __getitem__(self, platform):
        return self._readers()[platform]

    def __iter__(self):
        return iter(self._readers())

    def __len__(self):
        return len(self._readers())


def _send(data_dir) -> Callable[[Dict[str, Any]], bool]:
    def send(alert: Dict[str, Any]) -> bool:
        return notify._deliver(  # noqa: SLF001 -- the outbox's own retry/backoff
            data_dir,
            NOTIFY_BUCKET,
            str(alert["id"]),
            lambda: notify.notify(
                NOTIFY_EVENT,
                {
                    "project": alert["project"],
                    "short_index": alert["short_index"],
                    "day_link": alert["day_link"],
                    "slot_at": alert["slot_at"],
                    "platforms": alert["platforms"],
                    "cause": alert["cause"],
                },
                alert["reason"],
            ),
        )

    return send


def _read_only(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def photo_post_spool(storage_path: Path) -> Optional[Path]:
    """The photo-post spool to sweep too, when it is set, exists and is not this queue."""
    raw = os.environ.get(PHOTO_POST_QUEUE_ENV, "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    own = Path(storage_path) / "social_queue.sqlite3"
    if not path.is_file() or (own.exists() and path.resolve() == own.resolve()):
        return None
    return path


def run_post_receipts(
    conn,
    config,
    *,
    readers: Optional[Mapping[str, Any]] = None,
    visual: Any = "default",
    data_dir=None,
    now: Optional[datetime] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> post_receipt_store.ReceiptRun:
    """The receipt step of every drain pass: each due item of this queue and of the
    photo-post spool gets its receipt, and each red one its alert, pushed at once.
    Never raises; never touches a delivery row."""
    storage = Path(config.seo.storage_path)
    readers = readers if readers is not None else _LazyReaders(config)
    if visual == "default":
        from ...publishing.post_receipt_readers import draw_visual

        visual = draw_visual
    total = post_receipt_store.ReceiptRun()
    sources = [(post_receipt.SOURCE_QUEUE, None)]
    spool = photo_post_spool(storage)
    if spool is not None:
        sources.append((post_receipt.SOURCE_PHOTO_SPOOL, spool))
    for source, path in sources:
        source_conn = None
        try:
            if path is not None:
                source_conn = _read_only(path)
            run = post_receipt_store.run_due_receipts(
                conn, storage_path=storage, readers=readers, now=now, source=source,
                source_conn=source_conn, story_needed_for=story_needs, visual=visual,
                sleep=sleep, send=_send(data_dir),
            )  # fmt: skip
        except Exception as exc:  # noqa: BLE001 -- the receipt step never fails the drain
            # Said, never paused for: the receipt is an observer and must never block
            # a post (the posting passes pause a platform whose token is refused).
            cause = "access token refused" if is_auth_blocked(exc) else type(exc).__name__
            total.errors.append(f"receipts ({source}): not run ({cause}: {exc})")
            continue
        finally:
            if source_conn is not None:
                source_conn.close()
        total.written += run.written
        total.green += run.green
        total.red += run.red
        total.alerts += run.alerts
        total.errors += run.errors
        total.lines += run.lines
    return total


# --- the commands -------------------------------------------------------------------


def _split_item(item: str):
    project, sep, index = (item or "").partition("#")
    if not project:
        raise ValueError("name the item as <project>#<short index>")
    if sep and not index.isdigit():
        raise ValueError(f"{item!r}: the part after # must be the short index")
    return project, (int(index) if sep else None)


def _print_receipts(receipts, as_json: bool) -> None:
    if as_json:
        if len(receipts) == 1:
            print(json.dumps(receipts[0], indent=2, sort_keys=True, default=str))
        else:
            print(json.dumps({"receipts": receipts}, indent=2, sort_keys=True, default=str))
        return
    for receipt in receipts:
        print(post_receipt_check.render_summary(receipt), end="")


def cmd_queue_receipt(args, config) -> int:
    if args.queue_action == "receipt-check":
        return _cmd_check(args, config)
    if not args.latest and not args.item:
        print("Error: name an item (<project>#<short index>) or pass --latest")
        return 2
    conn = open_queue_db(Path(config.seo.storage_path))
    try:
        try:
            receipts = post_receipt_store.stored(conn, args.item, latest=bool(args.latest))
        except ValueError as exc:
            print(f"Error: {exc}")
            return 2
    finally:
        conn.close()
    if not receipts:
        what = "no receipt has been written yet" if args.latest else f"no receipt for {args.item}"
        print(f"RECEIPT none: {what}")
        return 1
    _print_receipts(receipts, bool(args.json))
    return 0


def _cmd_check(args, config, *, readers=None, visual="default", sleep=time.sleep) -> int:
    storage = Path(config.seo.storage_path)
    if args.photo_post:
        path = photo_post_spool(storage)
        if path is None:
            print(f"Error: {PHOTO_POST_QUEUE_ENV} names no photo-post spool to read")
            return 2
        source = post_receipt.SOURCE_PHOTO_SPOOL
    else:
        path = storage / "social_queue.sqlite3"
        source = post_receipt.SOURCE_QUEUE
        if not path.is_file():
            print(f"Error: no queue at {path}")
            return 2
    try:
        project, index = _split_item(args.item)
    except ValueError as exc:
        print(f"Error: {exc}")
        return 2
    conn = _read_only(path)
    try:
        indexes = [
            int(r[0])
            for r in conn.execute(
                "SELECT DISTINCT short_index FROM deliveries WHERE project_name=? AND shadow=0 "
                "ORDER BY short_index",
                (project,),
            )
        ]
        if index is None:
            if len(indexes) != 1:
                print(
                    f"Error: {project} has items {indexes or 'none'}; name one as "
                    f"{project}#<short index>"
                )
                return 2
            index = indexes[0]
        if index not in indexes:
            print(f"Error: no delivery rows for {project}#{index}")
            return 2
        if readers is None:
            from ...publishing.post_receipt_readers import build_readers

            readers = build_readers(config)
        if visual == "default":
            from ...publishing.post_receipt_readers import draw_visual

            visual = draw_visual
        folder = Path(tempfile.mkdtemp(prefix="gms-receipt-check-"))
        receipt = post_receipt_check.build_receipt(
            conn, project, index, readers=readers, now=datetime.now(timezone.utc),
            source=source, story_needed_for=story_needs, visual=visual,
            visual_path=folder / "overlay-check.png", sleep=sleep,
            spend_ledger=ledger_path(storage),
        )  # fmt: skip
    finally:
        conn.close()
    receipt["written_by"] = "queue receipt-check (read-only re-check; not stored)"
    _print_receipts([receipt], bool(args.json))
    return 0 if receipt["verdict"] == "green" else 1
