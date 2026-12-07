"""A day reel lands exactly once on each of the four Meta surfaces, end to end.

The queue holds the reel's Facebook and Instagram feed deliveries, published.
The dispatch drain's story pass then posts the one Instagram story through the
real story client and checks that Facebook's own story card for the reel is
there exactly once (the pipeline never posts a Facebook story for a reel), over
a strict fake HTTP session that fails on any request it was not scripted for.
A second drain sends nothing.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers import dispatch_queue
from gomoveshift.publishing import meta_story_clients as clients_mod
from gomoveshift.publishing import meta_surfaces as ms
from gomoveshift.publishing import story_variant
from gomoveshift.publishing.queue import AUTH_BLOCKED_PAUSE_REASON, enqueue, open_queue_db


@pytest.fixture(autouse=True)
def _rendition_is_the_master(monkeypatch):
    """The fake reels here are a few zero bytes: no ffmpeg rendition is made of them
    (``test_reel_story_in_spec_source`` covers the rendition step, ``test_day_reel_sights``
    the story file spec)."""
    monkeypatch.setattr(dispatch_queue, "ensure_instagram_rendition", lambda path, **_: path)
    monkeypatch.setattr(story_variant, "story_spec_problems", lambda _path: [])


GRAPH = "https://graph.facebook.com/v21.0"
CREDS = dict(page_id="111", ig_user_id="222", page_access_token="tok", graph_version="v21.0")  # noqa: S106
LINK = "https://gomoveshift.com/journal/a-trip/day-18"


class Response:
    def __init__(self, body, status=200):
        self.status_code, self._body, self.text = status, body, ""

    def json(self):
        return self._body


class StrictSession:
    """Answers only the requests a test scripts; anything else fails the test."""

    def __init__(self, answers):
        self.answers = answers  # (METHOD, url) -> list of bodies, consumed in order
        self.sent = []

    def _call(self, method, url, kwargs):
        key = (method, url.split("?")[0])
        self.sent.append(key)
        queue = self.answers.get(key)
        assert queue, f"unexpected outbound call {key}"
        answer = queue.pop(0)
        return answer if isinstance(answer, Response) else Response(answer)

    def post(self, url, **kwargs):
        return self._call("POST", url, kwargs)

    def get(self, url, **kwargs):
        return self._call("GET", url, kwargs)


def _queue(tmp_path, live):
    conn = open_queue_db(tmp_path)
    for platform, post_id in (("facebook", "900"), ("instagram", "800")):
        enqueue(conn, "day-reel-abc", 1, platform, "H" + platform, first_comment_text=LINK)
        conn.execute(
            "UPDATE deliveries SET status='published', platform_post_id=?, published_at=?, "
            "sidecar_path='plan.json' WHERE platform=?",
            (post_id, live.isoformat(), platform),
        )
    conn.commit()
    return conn


def _plan(video):
    media = SimpleNamespace(path=str(video), duration_seconds=30.0)
    payloads = SimpleNamespace(
        facebook=SimpleNamespace(description="Day 18 on the long road north past the bay"),
        instagram=SimpleNamespace(
            caption="Day 18 on the long road north past the bay. Full story at the link in our bio."
        ),
    )
    return SimpleNamespace(shorts=(SimpleNamespace(media=media, payloads=payloads),))


def _session(fb_stories, ig_stories):
    empty = {"data": []}
    return StrictSession(
        {
            ("GET", f"{GRAPH}/111/stories"): fb_stories,
            ("GET", f"{GRAPH}/111/video_reels"): [empty] * 4,
            ("GET", f"{GRAPH}/111/posts"): [empty] * 4,
            ("GET", f"{GRAPH}/222/stories"): ig_stories,
            ("GET", f"{GRAPH}/222/media"): [empty] * 4,
            ("POST", f"{GRAPH}/222/media"): [
                {"id": "c1", "uri": "https://rupload.facebook.com/ig-api-upload/v21.0/c1"}
            ],
            ("POST", "https://rupload.facebook.com/ig-api-upload/v21.0/c1"): [{"success": True}],
            ("GET", f"{GRAPH}/c1"): [{"status_code": "FINISHED", "id": "c1"}],
            ("GET", f"{GRAPH}/222/content_publishing_limit"): [
                {"data": [{"quota_usage": 3, "config": {"quota_total": 100}}]}
            ],
            ("POST", f"{GRAPH}/222/media_publish"): [{"id": "1799"}],
        }
    )


def _drain(conn, session, monkeypatch, alerts):
    monkeypatch.setattr(dispatch_queue, "load_publish_plan", lambda _: _plan(session.video))
    monkeypatch.setattr("gomoveshift.operator_hold.publish_hold", lambda *a, **k: None)
    clients = {
        "facebook": clients_mod.FacebookStoryClient(CREDS, session=session),
        "instagram": clients_mod.InstagramStoryClient(CREDS, session=session),
    }
    return dispatch_queue._post_reel_stories(
        conn, None, ("facebook", "instagram", "youtube"), clients=clients, alert=alerts.append,
        surfaces=ms.brand_surfaces(),
    )  # fmt: skip


def _story_posts(session):
    return [
        k
        for k in session.sent
        if k[1].endswith(("/video_stories", "/photo_stories", "/media_publish")) and k[0] == "POST"
    ]


def _world(tmp_path, fb_stories, ig_stories, minutes=20):
    live = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    conn = _queue(tmp_path, live)
    video = tmp_path / "short_01.mp4"
    video.write_bytes(b"\0" * 64)
    session = _session(fb_stories(live), ig_stories(live))
    session.video = video
    return conn, session, live


def _card(live, n=1):
    """Facebook's own story card(s) for the reel, made the minute it went live."""
    return {
        "data": [
            {"post_id": f"111_{5 + i}", "creation_time": live.isoformat(), "media_type": "video"}
            for i in range(n)
        ]
    }


EMPTY = {"data": []}


def test_one_feed_post_on_each_platform_one_ig_story_and_one_facebook_card(tmp_path, monkeypatch):
    # Intentionally changed: the posted story is read back once (third read), so the
    # fake now shows it there; recorded verified, the second drain sends nothing.
    seen = {"data": [{"id": "1799"}]}
    conn, session, _ = _world(tmp_path, lambda live: [_card(live)], lambda _: [EMPTY, EMPTY, seen])
    alerts = []
    result = _drain(conn, session, monkeypatch, alerts)
    assert result.posted == 1 and result.already_live == 1 and not alerts and not result.held
    feeds = conn.execute(
        "SELECT platform, COUNT(*) FROM deliveries WHERE status='published' GROUP BY platform"
    ).fetchall()
    assert sorted(map(tuple, feeds)) == [("facebook", 1), ("instagram", 1)]
    # the only story request is Instagram's one publish; Facebook's story is its own card
    assert _story_posts(session) == [("POST", f"{GRAPH}/222/media_publish")]
    marks = conn.execute(
        "SELECT surface, state, post_id FROM meta_surface_posts ORDER BY surface"
    ).fetchall()
    assert [tuple(m) for m in marks] == [
        ("facebook_story", "auto_verified", "111_5"),
        ("instagram_story", "live", "1799"),
    ]
    assert ms.recorded(conn, "day-reel-abc", "instagram_story")["source"] == ms.VERIFIED

    before = list(session.sent)
    again = _drain(conn, session, monkeypatch, alerts)
    assert session.sent == before  # second drain: recorded marks, not one request
    assert again.posted == 0


def test_a_doubled_facebook_card_is_pushed_and_never_posted(tmp_path, monkeypatch):
    # A missing card is posted by the pipeline (test_reel_stories_hand_closed.py).
    for n in (2,):
        conn, session, _ = _world(
            tmp_path / str(n), lambda live, n=n: [_card(live, n)], lambda _: [EMPTY, EMPTY]
        )
        alerts = []
        _drain(conn, session, monkeypatch, alerts)
        assert ("POST", f"{GRAPH}/111/video_stories") not in session.sent
        assert len(alerts) == 1 and alerts[0].startswith("META STORY CHECK")


def test_an_auto_shared_instagram_story_stops_ours_and_raises_the_alarm(tmp_path, monkeypatch):
    def ig(live):
        made = {"data": [{"id": "1788", "timestamp": live.isoformat()}]}
        return [made]

    conn, session, _ = _world(tmp_path, lambda live: [_card(live)], ig)
    alerts = []
    result = _drain(conn, session, monkeypatch, alerts)
    assert _story_posts(session) == []
    assert result.already_live == 2 and len(alerts) == 1 and "auto-share" in alerts[0].lower()


def test_a_refused_token_pauses_instagram_and_the_next_drain_leaves_it_alone(tmp_path, monkeypatch):
    conn, session, _ = _world(tmp_path, lambda live: [_card(live)], lambda _: [EMPTY, EMPTY])
    refused = {"error": {"code": 190, "message": "Error validating access token"}}
    session.answers[("POST", f"{GRAPH}/222/media_publish")] = [Response(refused, 400)]
    alerts = []
    result = _drain(conn, session, monkeypatch, alerts)
    assert result.posted == 0 and any("access token refused" in h for h in result.held)
    reason = conn.execute("SELECT reason FROM platform_pauses WHERE platform='instagram'")
    assert reason.fetchone()[0].startswith(AUTH_BLOCKED_PAUSE_REASON)
    mark = conn.execute(
        "SELECT state FROM meta_surface_posts WHERE surface='instagram_story'"
    ).fetchone()
    assert mark is None or mark[0] == "container"  # never "answer lost": asked again later

    before = [k for k in session.sent if "/222/" in k[1]]
    _drain(conn, session, monkeypatch, alerts)
    assert [k for k in session.sent if "/222/" in k[1]] == before  # paused: not one request


def test_a_facebook_video_story_over_sixty_seconds_is_refused_before_any_request():
    """Only if a brand sets a reel's Facebook story to ``pipeline``: Page video
    stories run 3 to 60 s, so a longer reel is refused for good, nothing sent."""
    client = clients_mod.FacebookStoryClient(CREDS, session=StrictSession({}))
    reel = ms.Content(key="day-reel-abc", kind="video", feed={}, video_seconds=75.0)
    with pytest.raises(ms.StoryNotSentError, match="60") as refused:
        client.publish_story(reel)
    assert refused.value.permanent
