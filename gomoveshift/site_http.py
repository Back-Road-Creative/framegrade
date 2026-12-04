"""The one way framegrade talks to the GoMoveShift site: always with a named agent.

The site answers HTTP 403 to Python's default ``Python-urllib/3.x`` agent and 200 to a
named one (seen 2026-12-04 on ``/journal-trips.json`` and ``/api/journal/<trip>``, #789;
the media bridge hit the same wall before). Every read or write of the site therefore
takes its headers from here: :func:`site_request` / :func:`open_site` for urllib,
:func:`site_headers` for a ``requests`` session. ``tests/test_site_http.py`` fails when
product code opens a URL with urllib anywhere else, outside a short list of modules that
never touch the site.
"""

from __future__ import annotations

import urllib.request
from typing import Mapping, Optional

#: The agent every site request names. The value #789 proved the site accepts.
SITE_USER_AGENT = "gomoveshift-day-reels"


def site_headers(headers: Optional[Mapping[str, str]] = None) -> dict:
    """``headers`` with ``User-Agent`` set to :data:`SITE_USER_AGENT`. A caller's own
    agent, in any letter case, is replaced: the site's agent is never optional."""
    out = {k: v for k, v in (headers or {}).items() if k.lower() != "user-agent"}
    out["User-Agent"] = SITE_USER_AGENT
    return out


def site_request(
    url: str,
    *,
    headers: Optional[Mapping[str, str]] = None,
    data: Optional[bytes] = None,
    method: Optional[str] = None,
) -> urllib.request.Request:
    """A urllib request for the site that names :data:`SITE_USER_AGENT`."""
    return urllib.request.Request(url, data=data, headers=site_headers(headers), method=method)


def open_site(
    url: str,
    *,
    timeout: float,
    headers: Optional[Mapping[str, str]] = None,
    handlers: tuple = (),
):
    """Open ``url`` on the site (through an opener built with ``handlers``, e.g. one
    that refuses redirects) with the named agent. Returns the response; raises what
    urllib raises."""
    opener = urllib.request.build_opener(*handlers)
    return opener.open(site_request(url, headers=headers), timeout=timeout)
