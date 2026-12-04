"""Meta's HTTP status and Graph error code on an error that carries nothing else from the response.

The Meta clients (``facebook_photo_client``, ``instagram_photo_client``) never put a platform
message, request, token or caption in an exception. Two integers are safe to keep and are what a
person needs to tell an outage (HTTP 5xx) from a refusal (HTTP 400, Graph code 100, 368, ...):
they ride on the raised error as ``http_status`` / ``meta_code`` / ``meta_subcode`` and at the
end of its message, so the delivery record (``deliveries.error_detail``) shows them too.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, TypeVar


@dataclass(frozen=True)
class MetaStatus:
    http_status: Optional[int] = None
    meta_code: Optional[int] = None
    meta_subcode: Optional[int] = None

    def text(self) -> str:
        """`` (HTTP 400, Meta error code 100, subcode 33)``; empty when nothing is known."""
        parts = []
        if self.http_status is not None:
            parts.append(f"HTTP {self.http_status}")
        if self.meta_code is not None:
            parts.append(f"Meta error code {self.meta_code}")
        if self.meta_subcode is not None:
            parts.append(f"subcode {self.meta_subcode}")
        return f" ({', '.join(parts)})" if parts else ""


NO_STATUS = MetaStatus()


def _int(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def read_status(response: Any) -> MetaStatus:
    """The response's HTTP status and Graph ``error.code`` / ``error_subcode`` (integers only)."""
    status = _int(getattr(response, "status_code", None))
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 -- an unreadable body names no code
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    error = error if isinstance(error, dict) else {}
    return MetaStatus(status, _int(error.get("code")), _int(error.get("error_subcode")))


E = TypeVar("E", bound=BaseException)


def with_status(error: E, status: Optional[MetaStatus]) -> E:
    """``error`` carrying ``status``: as attributes, and at the end of its message."""
    status = status or NO_STATUS
    error.http_status = status.http_status  # type: ignore[attr-defined]
    error.meta_code = status.meta_code  # type: ignore[attr-defined]
    error.meta_subcode = status.meta_subcode  # type: ignore[attr-defined]
    if status.text() and error.args:
        error.args = (f"{error.args[0]}{status.text()}", *error.args[1:])
    return error


def status_of(error: BaseException) -> MetaStatus:
    """The :class:`MetaStatus` :func:`with_status` put on ``error`` (none when it has none)."""
    return MetaStatus(
        _int(getattr(error, "http_status", None)),
        _int(getattr(error, "meta_code", None)),
        _int(getattr(error, "meta_subcode", None)),
    )
