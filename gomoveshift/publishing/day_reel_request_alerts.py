"""A day reel stopped before it is queued reaches the owner's phone.

``day-reels --apply`` refuses a request for good (a failed privacy render, text that
cannot be burned, location metadata left in) or holds it for the next run (no journal
link yet, the day not public, the photo post not live, privacy models unverified).
Before this module a refusal only printed a line in the cron log, and a hold raised a
health incident after 24 hours: a reel could miss its slot with no one told (found by
the rehearsal's drills, 2026-12-04).

Now a refusal is pushed on the run that makes it, and a hold once it has lasted
:data:`HOLD_ALERT_AFTER`, one push per request and state, retried on later runs until
delivered. A request that stops being held is forgotten, so a later hold alerts again.
State lives in ``<day_reels state>/request_alerts/``.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List

#: A hold this old reaches the phone: the reel books about three hours after its day's
#: photo post, so an hour or two of waiting is already eating into its slot.
HOLD_ALERT_AFTER = timedelta(hours=2)
ALERT_DIR = "request_alerts"
ALERTED_STATES = ("refused", "held")


def _dir(state_dir: Path) -> Path:
    return Path(state_dir) / ALERT_DIR


def _path(state_dir: Path, name: str, state: str) -> Path:
    digest = hashlib.sha256(f"{state}\0{name}".encode()).hexdigest()[:16]
    return _dir(state_dir) / f"{state}-{digest}.json"


def _write(path: Path, doc: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(doc, stream, indent=2, sort_keys=True)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _read(path: Path) -> Dict[str, Any]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def note(state_dir: Path, outcomes: Iterable[Any], now_utc: str) -> None:
    """Record this run's refusals and holds; forget the holds of requests no longer held."""
    for outcome in outcomes:
        if outcome.state not in ALERTED_STATES:
            if outcome.state != "done":  # "done" is a later run's look at a finished one
                _path(state_dir, outcome.name, "held").unlink(missing_ok=True)
            continue
        path = _path(state_dir, outcome.name, outcome.state)
        doc = _read(path)
        _write(path, {
            "name": outcome.name, "state": outcome.state, "reason": outcome.reason,
            "first_seen": doc.get("first_seen") or now_utc, "pushed_at": doc.get("pushed_at"),
        })  # fmt: skip


def due(state_dir: Path, now: datetime) -> List[Dict[str, Any]]:
    """Alerts the phone has not had: every refusal, and holds older than the grace."""
    out = []
    folder = _dir(state_dir)
    if not folder.is_dir():
        return out
    for path in sorted(folder.glob("*.json")):
        doc = _read(path)
        if not doc or doc.get("pushed_at"):
            continue
        try:
            first = datetime.fromisoformat(str(doc["first_seen"]))
        except (KeyError, ValueError):
            continue
        if doc.get("state") == "held" and now - first < HOLD_ALERT_AFTER:
            continue
        out.append({**doc, "path": str(path)})
    return out


def text_of(alert: Dict[str, Any]) -> str:
    if alert["state"] == "refused":
        return f"day reel {alert['name']} was refused and will not post: {alert['reason']}"
    return (
        f"day reel {alert['name']} has been held since {alert['first_seen']} and is not "
        f"queued yet: {alert['reason']}"
    )


def push_due(state_dir: Path, now: datetime, send: Callable[[Dict[str, Any], str], bool]) -> int:
    """Push each due alert with ``send(alert, text)``; marked only when it went out."""
    sent = 0
    for alert in due(state_dir, now):
        if send(alert, text_of(alert)):
            path = Path(alert.pop("path"))
            _write(path, {**alert, "pushed_at": now.isoformat()})
            sent += 1
    return sent


def notify_sender(data_dir=None) -> Callable[[Dict[str, Any], str], bool]:
    """``send`` through the console's notify outbox (its retry and backoff)."""
    from ..console import notify

    def send(alert: Dict[str, Any], text: str) -> bool:
        key = Path(alert["path"]).stem
        return notify._deliver(  # noqa: SLF001 -- the outbox's own retry/backoff
            data_dir,
            "day_reel_request",
            key,
            lambda: notify.notify("day_reel_held", {"project": alert["name"]}, text),
        )

    return send
