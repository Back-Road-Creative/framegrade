"""day-reels reads the site with a named User-Agent.

On 2026-12-04 gomoveshift.com answered HTTP 403 to urllib's default agent
("Python-urllib/3.12") on both ``/journal-trips.json`` and ``/api/journal/<trip>``
while a named agent got 200, so every day reel was held as "no journal day link".
"""

import io
import urllib.error
import urllib.request

import pytest

from gomoveshift.publishing import day_reels

# conftest stubs journal_day_public for every test; this one checks the real read.
_REAL_DAY_PUBLIC = day_reels.journal_day_public


class _Response(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def sent(monkeypatch):
    """Every request day-reels sends, answered 200 with a trip whose day 19 is public."""
    requests = []

    class _Opener:
        def __init__(self, director):
            self.director = director

        def open(self, request, timeout=None):
            requests.append((request, dict(self.director.addheaders)))
            return _Response(b'{"days": {"19": {"heading": "Day 19", "photos": []}}}')

    real_build = urllib.request.build_opener

    def build_opener(*handlers):
        return _Opener(real_build(*handlers))

    monkeypatch.setattr(day_reels.urllib.request, "build_opener", build_opener)
    return requests


def _agent(request, opener_headers):
    # urllib sends the request's own User-agent over the opener's default one.
    return request.get_header("User-agent") or opener_headers.get("User-agent", "")


def test_trip_list_fetch_names_its_agent(sent):
    day_reels._fetch_trips()
    assert sent, "the trip list was never fetched"
    agent = _agent(*sent[-1])
    assert agent == day_reels.SITE_USER_AGENT
    assert not agent.startswith("Python-urllib")


def test_public_day_check_names_its_agent(sent):
    assert _REAL_DAY_PUBLIC("https://gomoveshift.com/journeys/ireland-2026-11/#day-19") is True
    assert sent, "the trip was never read"
    agent = _agent(*sent[-1])
    assert agent == day_reels.SITE_USER_AGENT
    assert not agent.startswith("Python-urllib")
