"""The one Meta Graph request helper the Facebook, Instagram and photo
clients share.

Each client keeps its own ``raise_for_error`` hook: the Graph error body is
the same for every platform, but the exception it maps to is not
(``FacebookPermanentError`` vs ``InstagramPermanentError`` vs
``PhotoPermanentError``, each with its own recovery wording). This module
owns only what was identical across the three: the base URL, the JSON
decode, and the "status >= 400 OR an ``error`` object in a 200 body" gate.
"""

from __future__ import annotations

import io
import json
from typing import Any, Callable, Dict, Optional

from gomoveshift.publishing.meta_auth import DEFAULT_GRAPH_VERSION

#: ``(status_code, body)`` -> raises the platform's own error. Called only
#: when the response is a Graph error; a return from it is never expected.
GraphErrorHook = Callable[[int, dict], None]

#: ``(connect, read)`` seconds for every Graph request that names none.
#: requests waits forever by default: on 2026-11-11 one Graph read hung
#: ``dispatch-queue --apply`` 21 h on a dead connection, holding the dispatch
#: lock. While a body is SENT, urllib3 applies the connect bound, not the
#: read one, and a ``bytes`` body goes out in one ``sendall`` whose deadline
#: covers all of it: a reel had to finish uploading within 10 s or fail with
#: "The write operation timed out". ``graph_post`` therefore sends a bytes
#: body as a file, in 16 KB blocks that each get the full bound.
GRAPH_TIMEOUT = (10, 120)

#: Meta's throttling error codes for the Pages and Instagram calls this package
#: makes (Graph API "Rate Limits", throttling error codes): 4 app, 17 user,
#: 32 Pages (user or app token), 613 custom, 80001 Pages business use case
#: (Page token), 80002 Instagram business use case. The call was refused for
#: volume; the request itself is fine and is asked again after a wait. One set,
#: shared by every Meta client here.
META_THROTTLE_CODES = frozenset({4, 17, 32, 613, 80001, 80002})


def throttle_wait(response: Any) -> Optional[float]:
    """Seconds Meta says to wait before the next call, from the response's
    headers, or None: ``Retry-After`` (seconds) and
    ``X-Business-Use-Case-Usage`` ``estimated_time_to_regain_access``
    (minutes, per business object; the longest wins). Anything unreadable is
    ignored: the caller's own backoff still applies."""
    headers = getattr(response, "headers", None)
    if not hasattr(headers, "get"):
        return None
    waits = []
    retry = headers.get("Retry-After")
    if isinstance(retry, str) and retry.strip().isdigit():
        waits.append(float(retry.strip()))
    usage = headers.get("X-Business-Use-Case-Usage")
    try:
        parsed = json.loads(usage) if isinstance(usage, str) else None
    except ValueError:
        parsed = None
    for entries in parsed.values() if isinstance(parsed, dict) else ():
        for entry in entries if isinstance(entries, list) else ():
            minutes = (
                entry.get("estimated_time_to_regain_access") if isinstance(entry, dict) else None
            )
            if type(minutes) in (int, float) and minutes > 0:
                waits.append(float(minutes) * 60)
    return max(waits) if waits else None


def raise_graph_error(
    response: Any, body: dict, raise_for_error: Callable[..., None], *args, **kwargs
) -> None:
    """``raise_for_error(status, body, ...)`` with Meta's wait (:func:`throttle_wait`)
    attached to the error it raises as ``retry_after_s``, when the response gave one."""
    try:
        raise_for_error(response.status_code, body, *args, **kwargs)
    except Exception as exc:  # re-raised as it is, with the wait attached
        wait = throttle_wait(response)
        if wait is not None:
            exc.retry_after_s = wait
        raise


def is_throttled(exc: BaseException) -> bool:
    """True when ``exc`` (or what it was raised from) is Meta refusing a call for
    volume: an error class marked ``throttle = True`` (the clients' rate-limit and
    publishing-limit errors), followed through explicit ``raise ... from``."""
    seen = 0
    while exc is not None and seen < 8:
        if getattr(exc, "throttle", False) is True:
            return True
        exc, seen = exc.__cause__, seen + 1
    return False


def graph_base_url(graph_version: Optional[str] = None) -> str:
    """``https://graph.facebook.com/<version>``; the default version applies
    when a credential record omits one."""
    return f"https://graph.facebook.com/{graph_version or DEFAULT_GRAPH_VERSION}"


def _graph_json(response: Any, raise_for_error: GraphErrorHook) -> Dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        body = {}
    # Graph can answer 200 with an `error` object in the body (the exact
    # shape that hid the TikTok creator_info defect). Gating only on the
    # status code lets such a body through as success: `body["id"]` then
    # raises a bare KeyError, which the dispatcher classifies as RETRYABLE
    # and retries a permanently-rejected post forever.
    if response.status_code >= 400 or (body or {}).get("error"):
        raise_graph_error(response, body, raise_for_error)
    return body


def graph_post(session: Any, url: str, raise_for_error: GraphErrorHook, **kwargs) -> Dict[str, Any]:
    """POST through ``session`` and return the decoded body, or let
    ``raise_for_error`` raise the platform error. ``GRAPH_TIMEOUT`` applies
    unless the caller passes its own ``timeout``. A bytes body (a byte
    upload) is streamed in blocks; see ``GRAPH_TIMEOUT``."""
    kwargs.setdefault("timeout", GRAPH_TIMEOUT)
    if isinstance(kwargs.get("data"), (bytes, bytearray, memoryview)):
        # requests still sends Content-Length (no chunked encoding): rupload
        # reads the length, and the file_size header must match it.
        kwargs["data"] = io.BytesIO(kwargs["data"])
    return _graph_json(session.post(url, **kwargs), raise_for_error)


def graph_get(session: Any, url: str, raise_for_error: GraphErrorHook, **kwargs) -> Dict[str, Any]:
    """GET through ``session``; same contract as ``graph_post``."""
    kwargs.setdefault("timeout", GRAPH_TIMEOUT)
    return _graph_json(session.get(url, **kwargs), raise_for_error)
