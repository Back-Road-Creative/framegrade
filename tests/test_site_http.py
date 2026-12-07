"""Every request to the GoMoveShift site names its agent (``gomoveshift.site_http``).

The site answers HTTP 403 to Python's default ``Python-urllib/3.x`` agent. That has
held work twice (the workspaces media bridge, then every day reel on 2026-12-04, #789),
so the agent is set in one place and a scan keeps any product code from opening a URL
around it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from gomoveshift import site_http

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "gomoveshift"

#: Modules that open URLs with urllib but never on the GoMoveShift site, each for a
#: reason. Keep it small: a module that reads the site belongs in ``site_http``.
ALLOWED = {
    # Nominatim's usage policy wants the app's own agent; it sends one.
    "gomoveshift/pipeline/forward_geocode.py": "OpenStreetMap Nominatim, its own named agent",
    # Overpass likewise, with the operator's contact (GMS_OVERPASS_CONTACT).
    "gomoveshift/pipeline/overpass_source.py": "OpenStreetMap Overpass, its own named agent",
    "gomoveshift/pipeline/photos/aesthetic.py": "a pinned model file download, sha256-checked",
    "gomoveshift/pipeline/boundary_proof.py": "pinned census boundary archives, sha256-checked",
    "gomoveshift/console/notify.py": "the owner's phone-alert server (ntfy), not the site",
    # A reel quote's cited lyric/poem page, read once before the Approve to verify it.
    "gomoveshift/publishing/reel_quote.py": "a quote's cited source page, not the site",
}

_URL_OPENERS = {"urlopen", "Request", "build_opener", "OpenerDirector"}


def _urllib_calls(source: str) -> list:
    """``(line, name)`` for every urllib URL-opening call in ``source``: the
    ``urllib.request.<name>(...)`` form and a ``<name>`` imported from it."""
    tree = ast.parse(source)
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "urllib.request"
        for alias in node.names
        if alias.name in _URL_OPENERS
    }
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in _URL_OPENERS:
            owner = func.value
            if (
                isinstance(owner, ast.Attribute)
                and owner.attr == "request"
                and isinstance(owner.value, ast.Name)
                and owner.value.id == "urllib"
            ):
                found.append((node.lineno, func.attr))
        elif isinstance(func, ast.Name) and func.id in imported:
            found.append((node.lineno, func.id))
    return found


def _product_modules():
    for path in sorted(PACKAGE.rglob("*.py")):
        yield path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")


def test_no_product_module_opens_a_url_around_the_site_helper():
    stray = []
    for rel, source in _product_modules():
        if rel == "gomoveshift/site_http.py" or rel in ALLOWED:
            continue
        stray += [f"{rel}:{line} calls {name}" for line, name in _urllib_calls(source)]
    assert not stray, (
        "open the GoMoveShift site through gomoveshift.site_http (it names the agent the "
        "site needs), or add the module to ALLOWED with why it is not the site:\n"
        + "\n".join(stray)
    )


def test_every_allowed_module_still_opens_urls_so_the_list_stays_small():
    for rel in ALLOWED:
        source = (ROOT / rel).read_text(encoding="utf-8")
        assert _urllib_calls(source), f"{rel} opens no URL any more: drop it from ALLOWED"


@pytest.mark.parametrize(
    "source",
    [
        "import urllib.request\nurllib.request.urlopen('https://gomoveshift.com/x')\n",
        "import urllib.request\nr = urllib.request.Request('https://gomoveshift.com/x')\n",
        "from urllib.request import urlopen\nurlopen('https://gomoveshift.com/x')\n",
        "from urllib.request import urlopen as fetch\nfetch('https://gomoveshift.com/x')\n",
        "import urllib.request\nurllib.request.build_opener().open('https://x')\n",
    ],
)
def test_the_scan_catches_a_bare_urlopen(source):
    assert _urllib_calls(source)


def test_the_scan_ignores_code_that_only_names_the_helper():
    source = "from gomoveshift import site_http\nsite_http.site_request('https://x')\n"
    assert _urllib_calls(source) == []


def test_modules_that_read_the_site_use_the_helper():
    """Whatever library they use, the site's readers take the agent from the helper."""
    for rel in (
        "gomoveshift/publishing/day_reels.py",
        "gomoveshift/journal_day/site.py",
        "gomoveshift/publishing/photo_image_url.py",
        "gomoveshift/publishing/instagram_photo_delivery.py",
    ):
        source = (ROOT / rel).read_text(encoding="utf-8")
        assert "site_http" in source, f"{rel} reads the site without gomoveshift.site_http"


def test_the_helper_always_names_the_agent_even_over_a_caller_header():
    request = site_http.site_request(
        "https://gomoveshift.com/journal-trips.json",
        headers={"Accept": "application/json", "User-Agent": "Python-urllib/3.12"},
    )
    assert request.get_header("User-agent") == site_http.SITE_USER_AGENT
    assert request.get_header("Accept") == "application/json"
    headers = site_http.site_headers({"user-agent": "python-requests/2", "X-Journal-Ts": "1"})
    assert headers == {"User-Agent": site_http.SITE_USER_AGENT, "X-Journal-Ts": "1"}


def test_day_reels_uses_the_shared_agent():
    from gomoveshift.publishing import day_reels

    assert day_reels.SITE_USER_AGENT == site_http.SITE_USER_AGENT
    assert not site_http.SITE_USER_AGENT.lower().startswith(("python", "curl"))


class _Session:
    def __init__(self):
        self.sent = []

    def request(self, method, url, data=None, headers=None, timeout=None):
        self.sent.append(dict(headers or {}))
        return _Answer()

    def get(self, url, **kw):
        self.sent.append(dict(kw.get("headers") or {}))
        return _Answer()


class _Answer:
    status_code = 200
    text = "{}"
    headers = {"Content-Type": "image/jpeg"}

    def json(self):
        return {}


def test_journal_day_reads_and_writes_the_site_with_the_named_agent():
    from gomoveshift.journal_day import site

    session = _Session()
    site.fetch_trips("https://gomoveshift.com", session=session)
    client = site.JournalClient("https://gomoveshift.com", "k", session=session)
    client.day("ireland-2026-11", 19)
    client.save_day("ireland-2026-11", 19, "Day 19", "text", [])
    assert len(session.sent) == 3
    for headers in session.sent:
        assert headers.get("User-Agent") == site_http.SITE_USER_AGENT
    assert "X-Journal-Sig" in session.sent[1], "the signature headers are kept"


def test_the_photo_url_checks_fetch_with_the_named_agent(tmp_path, monkeypatch):
    import requests

    from gomoveshift.publishing import instagram_photo_delivery, photo_image_url

    session = _Session()
    photo_image_url.verify_image_url(
        "https://gomoveshift.com/images/journeys/x/photo-001.jpg",
        session=session,
        site_root=tmp_path,
    )
    assert session.sent[-1].get("User-Agent") == site_http.SITE_USER_AGENT

    seen = []

    class _Streamed:
        status_code = 200
        headers = {"content-type": "image/jpeg"}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def iter_content(self, size):
            return iter([b"jpeg"])

    class _Fake:
        trust_env = True

        def get(self, url, **kw):
            seen.append(dict(kw.get("headers") or {}))
            return _Streamed()

    monkeypatch.setattr(requests, "Session", _Fake)
    assert instagram_photo_delivery.fetch_image("https://gomoveshift.com/i.jpg") == b"jpeg"
    assert seen[-1].get("User-Agent") == site_http.SITE_USER_AGENT
