"""A push a week before a publishing token expires, once per token per expiry date.

Reads ``token_expiry.token_expiry_report`` (Meta user token, Instagram data access, TikTok
refresh token; Facebook posts through the Meta record, so it is covered by the same rows). YouTube
has no readable expiry in its record, so it has no row. The hourly drain calls
``push_token_expiry_warnings``; the credentials are read at most once a day. A token whose
expiry cannot be read is reported once, not skipped; a missing record (platform not set up) is
not pushed. SECRETS RULE: the push names the token and its date, never a value."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from gomoveshift.publishing import token_expiry

logger = logging.getLogger(__name__)

WARN_DAYS = 7
STATE_FILENAME = "token_expiry_warnings.json"


def _load(path: Path) -> dict:
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    if not isinstance(state.get("pushed"), dict):
        state["pushed"] = {}
    return state


def _save(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True))
    tmp.replace(path)


def _message(row: dict) -> Optional[tuple[str, str]]:
    """``(dedupe key, text)`` for a row that needs a push, else None."""
    label = f"{row['platform']} {row['what']}"
    if row.get("status") == "unreadable":
        return (
            f"{label}|unreadable",
            f"The {label} expiry could not be read, so it cannot be watched. "
            f"Check the {row['platform']} credential record.",
        )
    if "days_left" not in row or row["days_left"] > WARN_DAYS:
        return None
    days = row["days_left"]
    when = "has expired" if days < 0 else f"expires in {days} day(s)"
    fix = row.get("fix") or f"refresh the {row['platform']} token"
    return (
        f"{label}|{row['expires_at']}",
        f"The {label} {when} ({row['expires_at']}); posting stops when it does. To fix: {fix}.",
    )


def push_token_expiry_warnings(
    state_dir: Path,
    send: Callable[[str, str], bool],
    now: Optional[datetime] = None,
    credentials_dir: Optional[Path] = None,
) -> int:
    """Push each due warning with ``send(key, text)``; returns how many went out. A push that
    did not go out stays due for the next pass; once every one is delivered the credentials are
    not read again until the next day."""
    now = now or datetime.now(timezone.utc)
    path = Path(state_dir) / STATE_FILENAME
    state = _load(path)
    today = now.date().isoformat()
    if state.get("checked_on") == today:
        return 0
    rows = token_expiry.token_expiry_report(now=now, credentials_dir=credentials_dir)
    # A token that reads again may be reported again if it breaks again.
    readable = {f"{r['platform']} {r['what']}|unreadable" for r in rows if "days_left" in r}
    for key in readable & set(state["pushed"]):
        del state["pushed"][key]
    sent = 0
    undelivered = False
    for row in rows:
        due = _message(row)
        if due is None or due[0] in state["pushed"]:
            continue
        if send(*due):
            state["pushed"][due[0]] = today
            sent += 1
        else:
            undelivered = True
    if not undelivered:
        state["checked_on"] = today
    _save(path, state)
    return sent
