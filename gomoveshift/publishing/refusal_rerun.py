"""A Short or reel refused or held for a pipeline reason runs again once per new release.

Owner, 2026-12-05: "the short isn't queued, I don't know why ... this stuff is
supposed to just happen." A Short refused at enqueue (``short_review_refused``,
``duplicate_content_refused``, ``near_duplicate_text_refused``) wrote no queue row and
one incident, and nothing ever ran it again; a YouTube row held as near-identical
(``needs_operator`` / ``youtube_distinct.HOLD_ERROR_CLASS``) waited for a person. A
fix released for the reason that refused it changed nothing for it.

Every such refusal and hold now records the code it was judged on
(:func:`code_version`: the installed ``gomoveshift-video`` version, plus the product's
commit when it can be read) in the queue's ``refusal_reruns`` table. Each
``dispatch-queue --apply`` pass calls :func:`rerun_refusals`: an item whose recorded
version is not the running one (or that has none: refused before this table existed)
runs once through its normal path -- ``enqueue_from_plan_sidecar`` for a refusal, the
near-identical check (and its deterministic heal, ``youtube_text_heal``) for a hold --
and the running version is recorded whatever the outcome. So it runs exactly once per
release: one that passes is queued for its slot (or released back to ``queued``) and its
refusal incident is resolved; one refused again stays as it is, and its incident is
re-written only when the reason changed (``enqueue_from_plan._raise_refusal_incident``
dedupes on the reason), so the one alert stands and nothing repeats.

Never touched: anything a person decided -- a ``cancelled`` row (the owner's Reject),
a discarded day reel, a refusal incident a person resolved -- and a privacy hold, which
``dispatch`` leaves due rows in without a refusal at all. No model is called.
"""

from __future__ import annotations

import functools
import importlib.metadata
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional

logger = logging.getLogger(__name__)

TABLE = "refusal_reruns"
#: Incident kinds ``enqueue_from_plan`` raises for a Short it would not queue.
RERUN_KINDS = ("short_review_refused", "duplicate_content_refused", "near_duplicate_text_refused")

_DDL = (
    f"CREATE TABLE IF NOT EXISTS {TABLE} ("
    "key TEXT PRIMARY KEY, code_version TEXT NOT NULL, reason TEXT, updated_at TEXT NOT NULL)"
)


@functools.lru_cache(maxsize=1)
def code_version() -> str:
    """The running code: the installed distribution's version, ``+<commit>`` when the
    product's commit can be read (``health.store.product_sha``)."""
    from ..health.store import DIST_NAME, product_sha

    try:
        version = importlib.metadata.version(DIST_NAME)
    except importlib.metadata.PackageNotFoundError:
        version = "unknown"
    sha = product_sha()
    return f"{version}+{sha[:12]}" if sha else version


def refusal_key(project_name: str, short_index: int) -> str:
    return f"refused:{project_name}:{short_index}"


def hold_key(delivery_id: int) -> str:
    return f"held:{delivery_id}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def record(conn, key: str, reason: Optional[str] = None, *, version: Optional[str] = None) -> None:
    """``key`` was judged on ``version`` (the running code unless named)."""
    conn.execute(_DDL)
    conn.execute(
        f"INSERT INTO {TABLE} (key, code_version, reason, updated_at) VALUES (?, ?, ?, ?) "  # noqa: S608
        "ON CONFLICT(key) DO UPDATE SET code_version=excluded.code_version, "
        "reason=COALESCE(excluded.reason, reason), updated_at=excluded.updated_at",
        (key, version or code_version(), (reason or "")[:500] or None, _now()),
    )


def judged_on(conn, key: str) -> Optional[str]:
    conn.execute(_DDL)
    row = conn.execute(f"SELECT code_version FROM {TABLE} WHERE key=?", (key,)).fetchone()  # noqa: S608
    return row[0] if row else None


@dataclass(frozen=True)
class Rerun:
    key: str
    outcome: str  # "queued" | "released" | "healed" | "still_refused" | "skipped"
    reason: str = ""

    def line(self) -> str:
        tail = f": {' '.join(self.reason.split())}" if self.reason else ""
        return f"REFUSAL_RERUN {self.key} {self.outcome}{tail}"


def _decided_by_owner(conn, project_name: str, short_index: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM deliveries WHERE project_name=? AND short_index=? AND status='cancelled' "
        "AND shadow=0 LIMIT 1",
        (project_name, short_index),
    ).fetchone()
    return row is not None


def _resolve(incidents_dir: Path, row: dict, why: str) -> None:
    from ..health.store import utc_iso, write_row

    row.update(resolved_at=utc_iso(), resolution_reason=why)
    try:
        write_row(incidents_dir, row)
    except OSError as exc:
        logger.warning("refusal-rerun: could not resolve %s: %s", row.get("key"), exc)


def _rerun_refusals(conn, incidents_dir: Path, version: str, day_public) -> List[Rerun]:
    from ..health.store import load_all
    from . import day_reel_gate, queue_time
    from .enqueue_from_plan import enqueue_from_plan_sidecar

    out: List[Rerun] = []
    rows, _bad = load_all(incidents_dir)
    seen = set()
    for row in sorted(rows, key=lambda r: str(r.get("detected_at") or "")):
        if row.get("kind") not in RERUN_KINDS or row.get("resolved_at"):
            continue
        project, index, sidecar = row.get("project"), row.get("short_index"), row.get("sidecar")
        if not isinstance(project, str) or not isinstance(index, int) or not sidecar:
            continue
        key = refusal_key(project, index)
        if key in seen or judged_on(conn, key) == version:
            continue
        seen.add(key)
        if _decided_by_owner(conn, project, index):
            record(conn, key, "owner cancelled", version=version)
            conn.commit()
            out.append(Rerun(key, "skipped", "a person cancelled it"))
            continue
        if not Path(sidecar).is_file():
            record(conn, key, "sidecar gone", version=version)
            conn.commit()
            out.append(Rerun(key, "skipped", f"sidecar gone: {sidecar}"))
            continue
        reel = project.startswith(day_reel_gate.PROJECT_PREFIX)
        try:
            result = enqueue_from_plan_sidecar(
                conn,
                sidecar,
                only={(project, index)},
                route=queue_time.PIPELINE,
                approved_in_chat=row.get("approved_in_chat") if reel else None,
                day_public=day_public if reel else None,
            )
        except Exception as exc:  # noqa: BLE001 -- one item never stops the others
            conn.rollback()
            reason = f"{type(exc).__name__}: {exc}"
            record(conn, key, reason, version=version)
            conn.commit()
            out.append(Rerun(key, "still_refused", reason))
            continue
        queued = [
            e for e in (*result.enqueued, *result.already_present) if e[:2] == (project, index)
        ]
        if queued:
            record(conn, key, None, version=version)
            conn.commit()
            _resolve(incidents_dir, row, f"re-run on {version}: queued")
            out.append(Rerun(key, "queued", ", ".join(f"{e[2]}#{e[3]}" for e in queued)))
            continue
        reason = next((r[2] for r in result.refused if r[:2] == (project, index)), "not queued")
        record(conn, key, reason, version=version)
        conn.commit()
        out.append(Rerun(key, "still_refused", reason))
    return out


def _rerun_holds(conn, version: str) -> List[Rerun]:
    from . import youtube_distinct as yd
    from .queue import STATUS_NEEDS_OPERATOR
    from .youtube_text_heal import release_if_distinct

    out: List[Rerun] = []
    held = conn.execute(
        "SELECT id FROM deliveries WHERE platform=? AND status=? AND error_class=? AND shadow=0 "
        "AND COALESCE(platform_upload_id, '') = '' ORDER BY id",
        (yd.PLATFORM, STATUS_NEEDS_OPERATOR, yd.HOLD_ERROR_CLASS),
    ).fetchall()
    for (delivery_id,) in held:
        key = hold_key(delivery_id)
        if judged_on(conn, key) == version:
            continue
        try:
            outcome, reason = release_if_distinct(conn, delivery_id)
        except Exception as exc:  # noqa: BLE001 -- one row never stops the others
            conn.rollback()
            outcome, reason = "still_refused", f"{type(exc).__name__}: {exc}"
        record(conn, key, reason or None, version=version)
        conn.commit()
        out.append(Rerun(key, outcome, reason))
    return out


def rerun_refusals(
    conn,
    *,
    incidents_dir: Optional[Path] = None,
    version: Optional[str] = None,
    day_public: Optional[Callable[[str], bool]] = None,
) -> List[Rerun]:
    """Run every refused or held item not yet judged on ``version`` (the running code)
    once through its normal path; see the module docstring. Never raises for one item."""
    from ..health.store import default_data_root, default_incidents_dir

    version = version or code_version()
    directory = incidents_dir or default_incidents_dir(default_data_root())
    return _rerun_refusals(conn, directory, version, day_public) + _rerun_holds(conn, version)
