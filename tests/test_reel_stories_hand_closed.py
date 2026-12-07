"""Every reel gets its Facebook and Instagram story, hand-closed rows included.

A row closed as already-posted or live-elsewhere has a permalink but no post id;
its story pass reads the live post from the account first. Facebook's own story
card is awaited for the grace period and, if it never comes, posted once by the
pipeline; an existing card is never doubled.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers import dispatch_queue
from gomoveshift.publishing import meta_surfaces as ms
from gomoveshift.publishing import story_variant
from gomoveshift.publishing.queue import enqueue, open_queue_db


@pytest.fixture(autouse=True)
def _rendition_is_the_master(monkeypatch):
    """The fake reels here are a few zero bytes: no ffmpeg rendition is made of them
    (``test_reel_story_in_spec_source`` covers the rendition step, ``test_day_reel_sights``
    the story file spec)."""
    monkeypatch.setattr(dispatch_queue, "ensure_instagram_rendition", lambda path, **_: path)
    monkeypatch.setattr(story_variant, "story_spec_problems", lambda _path: [])


CAPTION = "Day 18 on the long road north past the bay"
LINKS = {
    "facebook": "https://www.facebook.com/reel/900",
    "instagram": "https://www.instagram.com/reel/AbC/",
}


class FakeClient:
    def __init__(self, feed, stories):
        self.feed, self.stories, self.sent = feed, list(stories), []

    def read_feed(self, kind):
        return list(self.feed)

    def read_stories(self):
        return list(self.stories)

    def publish_story(self, content):
        self.sent.append(content.key)
        return "fbstory1"

    def start_story(self, content):
        self.sent.append(content.key)
        return "container1"

    def finish_story(self, container_id):
        return "igstory1"


def _closed_queue(tmp_path, live, platforms=("facebook", "instagram"), project="day-reel-abc"):
    conn = open_queue_db(tmp_path)
    for platform in platforms:
        enqueue(conn, project, 1, platform, "H" + platform, first_comment_text=None)
        conn.execute(
            "UPDATE deliveries SET status='published', permalink=?, published_at=?, "
            "sidecar_path='plan.json' WHERE platform=? AND project_name=?",
            (LINKS[platform], live.isoformat(), platform, project),
        )
    conn.commit()
    return conn


def _plan(tmp_path):
    video = tmp_path / "short_01.mp4"
    video.write_bytes(b"\0" * 8)
    media = SimpleNamespace(path=str(video), duration_seconds=30.0)
    payloads = SimpleNamespace(
        facebook=SimpleNamespace(description=CAPTION),
        instagram=SimpleNamespace(caption=CAPTION + ". Full story at the link in our bio."),
    )
    return lambda _: SimpleNamespace(shorts=(SimpleNamespace(media=media, payloads=payloads),))


def _run(conn, tmp_path, monkeypatch, clients):
    monkeypatch.setattr(dispatch_queue, "load_publish_plan", _plan(tmp_path))
    monkeypatch.setattr("gomoveshift.operator_hold.publish_hold", lambda *a, **k: None)
    return dispatch_queue._post_reel_stories(
        conn, None, ("facebook", "instagram"), clients=clients, alert=lambda _: None,
        surfaces=ms.brand_surfaces(),
    )  # fmt: skip


def _post(live):
    return dict(id="900", created=live, text=CAPTION)


def test_a_hand_closed_reel_still_gets_its_instagram_story_and_facebook_check(
    tmp_path, monkeypatch
):
    posted_at = datetime.now(timezone.utc) - timedelta(hours=1)
    conn = _closed_queue(tmp_path, datetime.now(timezone.utc) - timedelta(minutes=2))
    card = dict(id="111_5", created=posted_at + timedelta(minutes=1))
    fb = FakeClient([_post(posted_at)], [card])
    ig = FakeClient([dict(id="800", created=posted_at, text=CAPTION + ". Full story")], [])
    result = _run(conn, tmp_path, monkeypatch, {"facebook": fb, "instagram": ig})
    assert result is not None and not result.held
    assert ig.sent == ["day-reel-abc"] and fb.sent == []
    marks = conn.execute("SELECT surface, state FROM meta_surface_posts ORDER BY surface")
    assert [tuple(m) for m in marks] == [
        ("facebook_story", "auto_verified"),
        ("instagram_story", "live"),
    ]


def test_a_hand_closed_reel_whose_live_post_is_not_in_the_feed_posts_nothing(tmp_path, monkeypatch):
    conn = _closed_queue(tmp_path, datetime.now(timezone.utc))
    fb, ig = FakeClient([], []), FakeClient([], [])
    result = _run(conn, tmp_path, monkeypatch, {"facebook": fb, "instagram": ig})
    assert ig.sent == [] and fb.sent == []
    assert len(result.held) == 2 and "not found" in result.held[0]


def _reel(live, kind_feed=None):
    return ms.Content(
        key="day-reel-abc", kind="video",
        feed={"facebook": ms.FeedPost("900", live)},
        match_texts=(CAPTION,), video_seconds=30.0,
    )  # fmt: skip


def _pass(conn, content, client, now):
    return ms.post_stories(
        conn, [content], surfaces=ms.brand_surfaces(), clients={"facebook": client},
        alert=lambda _: None, now=lambda: now,
    )  # fmt: skip


def test_facebook_story_is_posted_once_when_meta_made_none_after_the_grace(tmp_path):
    conn = open_queue_db(tmp_path)
    live = datetime.now(timezone.utc) - timedelta(minutes=30)
    client = FakeClient([_post(live)], [])
    result = _pass(conn, _reel(live), client, live + timedelta(minutes=30))
    assert client.sent == ["day-reel-abc"] and result.posted == 1
    assert ms.recorded(conn, "day-reel-abc", "facebook_story")["state"] == ms.LIVE
    _pass(conn, _reel(live), client, live + timedelta(minutes=45))
    assert client.sent == ["day-reel-abc"]  # a later pass never posts a second


def test_facebook_story_waits_through_the_grace_period(tmp_path):
    conn = open_queue_db(tmp_path)
    live = datetime.now(timezone.utc)
    client = FakeClient([_post(live)], [])
    result = _pass(conn, _reel(live), client, live + timedelta(minutes=5))
    assert client.sent == [] and result.waiting == 1


def test_facebook_story_is_never_posted_when_meta_made_one(tmp_path):
    conn = open_queue_db(tmp_path)
    live = datetime.now(timezone.utc) - timedelta(minutes=30)
    card = dict(id="111_5", created=live + timedelta(minutes=1))
    client = FakeClient([_post(live)], [card])
    result = _pass(conn, _reel(live), client, live + timedelta(minutes=30))
    assert client.sent == [] and result.already_live == 1
    assert ms.recorded(conn, "day-reel-abc", "facebook_story")["state"] == ms.AUTO_VERIFIED


@pytest.mark.parametrize("n", [2])
def test_two_facebook_cards_are_pushed_not_topped_up(tmp_path, n):
    conn = open_queue_db(tmp_path)
    live = datetime.now(timezone.utc) - timedelta(minutes=30)
    cards = [dict(id=f"111_{i}", created=live + timedelta(minutes=i)) for i in range(n)]
    client = FakeClient([_post(live)], cards)
    _pass(conn, _reel(live), client, live + timedelta(minutes=30))
    assert client.sent == []
    assert ms.recorded(conn, "day-reel-abc", "facebook_story")["state"] == ms.AUTO_WRONG


class CountingClient(FakeClient):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.feed_reads = 0

    def read_feed(self, kind):
        self.feed_reads += 1
        return super().read_feed(kind)


def test_an_old_hand_closed_reel_is_skipped_on_every_drain(tmp_path, monkeypatch):
    old = datetime.now(timezone.utc) - ms.STORY_POST_WINDOW - timedelta(hours=1)
    conn = _closed_queue(tmp_path, old)
    fb, ig = CountingClient([], []), CountingClient([], [])
    for _ in range(2):
        result = _run(conn, tmp_path, monkeypatch, {"facebook": fb, "instagram": ig})
        assert result is None or not result.held
    assert fb.feed_reads == 0 and ig.feed_reads == 0
    assert fb.sent == [] and ig.sent == []
    assert conn.execute("SELECT COUNT(*) FROM meta_surface_posts").fetchone()[0] == 0


ASSET = "asset:92dc876b"


def _published_card(live):
    return dict(id="111_5", created=live + timedelta(minutes=1))


def test_an_enqueued_asset_reel_gets_its_instagram_story_and_facebook_check(tmp_path, monkeypatch):
    posted_at = datetime.now(timezone.utc) - timedelta(hours=1)
    conn = _closed_queue(tmp_path, datetime.now(timezone.utc) - timedelta(minutes=2), project=ASSET)
    fb = FakeClient([_post(posted_at)], [_published_card(posted_at)])
    ig = FakeClient([dict(id="800", created=posted_at, text=CAPTION + ". Full story")], [])
    result = _run(conn, tmp_path, monkeypatch, {"facebook": fb, "instagram": ig})
    assert result is not None and not result.held
    assert ig.sent == [ASSET] and fb.sent == []
    marks = conn.execute(
        "SELECT content_key, surface, state FROM meta_surface_posts ORDER BY surface"
    )
    assert [tuple(m) for m in marks] == [
        (ASSET, "facebook_story", "auto_verified"),
        (ASSET, "instagram_story", "live"),
    ]


def test_a_reel_that_went_live_before_the_fix_still_gets_its_story_inside_the_window(
    tmp_path, monkeypatch
):
    posted_at = datetime.now(timezone.utc) - ms.STORY_POST_WINDOW + timedelta(hours=1)
    conn = _closed_queue(tmp_path, posted_at, project=ASSET)
    fb = FakeClient([_post(posted_at)], [_published_card(posted_at)])
    ig = FakeClient([dict(id="800", created=posted_at, text=CAPTION + ". Full story")], [])
    _run(conn, tmp_path, monkeypatch, {"facebook": fb, "instagram": ig})
    assert ig.sent == [ASSET]


SHAPES = [
    "day-reel-abc",
    ASSET,
    "ireland-2025-09-15-ballyvourney-kenmare",
    "nctopa-2026-03-04-rec0060-0061",
]


@pytest.mark.parametrize("project", SHAPES)
def test_every_project_shape_gets_both_stories_once_published_on_facebook_and_instagram(
    tmp_path, monkeypatch, project
):
    """Owner, 2026-12-05: every Facebook and Instagram post and reel gets its stories,
    whatever the project is called."""
    posted_at = datetime.now(timezone.utc) - timedelta(hours=1)
    conn = _closed_queue(tmp_path, posted_at + timedelta(minutes=1), project=project)
    fb = FakeClient([_post(posted_at)], [_published_card(posted_at)])
    ig = FakeClient([dict(id="800", created=posted_at, text=CAPTION + ". Full story")], [])
    _run(conn, tmp_path, monkeypatch, {"facebook": fb, "instagram": ig})
    assert ig.sent == [project]
    marks = conn.execute(
        "SELECT surface FROM meta_surface_posts WHERE content_key=? ORDER BY surface", (project,)
    )
    assert [m[0] for m in marks] == ["facebook_story", "instagram_story"]


def test_a_photo_delivery_is_left_to_the_photo_ledger(tmp_path):
    conn = _closed_queue(tmp_path, datetime.now(timezone.utc), project="media-bridge-r6")
    conn.execute("UPDATE deliveries SET upload_kind='facebook_page_photo'")
    conn.commit()
    assert dispatch_queue._reel_story_contents(conn, _plan(tmp_path)) == []


def test_a_later_short_of_a_plan_is_keyed_and_read_by_its_own_index(tmp_path):
    conn = _closed_queue(tmp_path, datetime.now(timezone.utc), project="nctopa-x")
    conn.execute("UPDATE deliveries SET short_index=2")
    conn.commit()
    plan = _plan(tmp_path)
    first, second = (SimpleNamespace(short_index=i) for i in (1, 2))
    second.media, second.payloads = plan(None).shorts[0].media, plan(None).shorts[0].payloads
    seen = SimpleNamespace(shorts=[first, second])
    keys = [c.key for c in dispatch_queue._reel_story_contents(conn, lambda _: seen)]
    assert keys == ["nctopa-x#2"]


def test_no_project_name_filter_in_the_story_selection():
    import inspect

    from gomoveshift.cli.handlers import meta_stories

    for fn in (dispatch_queue._reel_story_contents, meta_stories._content):
        src = inspect.getsource(fn)
        assert "project_name LIKE" not in src and "project_name GLOB" not in src, fn.__name__
        assert "startswith(" not in src and "day-reel" not in src, fn.__name__


def test_both_reel_name_shapes_are_listed_by_one_query(tmp_path):
    conn = _closed_queue(tmp_path, datetime.now(timezone.utc))
    for platform in ("facebook", "instagram"):
        enqueue(conn, ASSET, 1, platform, "H" + platform, first_comment_text=None)
    conn.execute(
        "UPDATE deliveries SET status='published', permalink=?, published_at=?, "
        "sidecar_path='plan.json' WHERE project_name=?",
        (LINKS["facebook"], datetime.now(timezone.utc).isoformat(), ASSET),
    )
    conn.commit()
    keys = {c.key for c in dispatch_queue._reel_story_contents(conn, _plan(tmp_path))}
    assert keys == {"day-reel-abc", ASSET}


def test_an_unreadable_sidecar_skips_that_reel_and_the_others_still_get_stories(
    tmp_path, monkeypatch
):
    posted_at = datetime.now(timezone.utc) - timedelta(hours=1)
    conn = _closed_queue(tmp_path, posted_at + timedelta(minutes=1), project=ASSET)
    for platform in ("facebook", "instagram"):
        enqueue(conn, "day-reel-bad", 1, platform, "B" + platform, first_comment_text=None)
    conn.execute(
        "UPDATE deliveries SET status='published', permalink=?, published_at=?, "
        "sidecar_path='gone.json' WHERE project_name='day-reel-bad'",
        (LINKS["facebook"], posted_at.isoformat()),
    )
    conn.commit()
    good = _plan(tmp_path)

    def load(path):
        if path == "gone.json":
            raise FileNotFoundError(path)
        return good(path)

    monkeypatch.setattr(dispatch_queue, "load_publish_plan", load)
    monkeypatch.setattr("gomoveshift.operator_hold.publish_hold", lambda *a, **k: None)
    fb = FakeClient([_post(posted_at)], [_published_card(posted_at)])
    ig = FakeClient([dict(id="800", created=posted_at, text=CAPTION + ". Full story")], [])
    dispatch_queue._post_reel_stories(
        conn, None, ("facebook", "instagram"), clients={"facebook": fb, "instagram": ig},
        alert=lambda _: None, surfaces=ms.brand_surfaces(),
    )  # fmt: skip
    assert ig.sent == [ASSET]


@pytest.mark.parametrize("project", SHAPES)
def test_share_story_finds_every_project_shape(tmp_path, monkeypatch, project):
    from gomoveshift.cli.handlers.meta_stories import _content

    monkeypatch.setattr(dispatch_queue, "load_publish_plan", _plan(tmp_path))
    conn = _closed_queue(tmp_path, datetime.now(timezone.utc), project=project)
    found = _content(conn, project, "instagram", None)
    assert found is not None and found.key == project and found.kind == "video"
