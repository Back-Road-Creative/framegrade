"""Never twice on any of the four Meta surfaces (owner, 2026-12-04).

Every fake here records its calls and fails the test on any call it was not
built for: a delete, a second publish, an unexpected read.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from gomoveshift.publishing import meta_surfaces as ms

LIVE = datetime(2026, 12, 3, 20, 7, tzinfo=timezone.utc)
LINK = "https://gomoveshift.com/journal/a-trip/day-18"
CAPTION = "Day 18: the long road north past the bay, rain clearing by noon"


class StrictClient:
    """A story client. Anything outside its contract fails the test."""

    def __init__(self, platform, *, stories=(), feed=(), publish=None, container=False):
        self.platform = platform
        self.stories = list(stories)
        self.feed = list(feed)
        self.calls = []
        self._publish = publish
        if container:
            self.statuses = []

    def __getattr__(self, name):  # delete_post, delete_story, ... never allowed
        raise AssertionError(f"unexpected outbound call {name}")

    def read_stories(self):
        self.calls.append("read_stories")
        return list(self.stories)

    def read_feed(self, kind):
        self.calls.append(f"read_feed:{kind}")
        return list(self.feed)

    def publish_story(self, content):
        self.calls.append("publish_story")
        if self._publish is not None:
            return self._publish(self, content)
        sid = f"{self.platform[:2]}story{len(self.stories) + 1}"
        self.stories.append(dict(id=sid, created=LIVE + timedelta(minutes=20)))
        return sid


class StrictContainerClient(StrictClient):
    """Instagram's container flow."""

    def __init__(self, platform, statuses, **kw):
        super().__init__(platform, **kw)
        self.statuses = list(statuses)

    def publish_story(self, content):
        raise AssertionError("an Instagram story goes through the container flow")

    def start_story(self, content):
        self.calls.append("start_story")
        return "container1"

    def finish_story(self, container_id):
        self.calls.append("finish_story")
        status = self.statuses.pop(0)
        if status == "IN_PROGRESS":
            raise ms.StoryPendingError(container_id)
        return "igstory1"


@pytest.fixture
def conn():
    db = sqlite3.connect(":memory:")
    yield db
    db.close()


def content(**over):
    base = dict(
        key="day-reel-abc",
        kind="video",
        feed={"facebook": ms.FeedPost("fbreel1", LIVE), "instagram": ms.FeedPost("igreel1", LIVE)},
        match_texts=(LINK, CAPTION),
        video_path=None,
        video_seconds=30.0,
    )
    base.update(over)
    return ms.Content(**base)


class Clock:
    def __init__(self, moment):
        self.moment = moment

    def __call__(self):
        return self.moment


#: Every story posted by the pipeline, for both types (the pipeline-story tests).
ALL = {t: {s: ms.PIPELINE for s in ms.SURFACES} for t in ms.CONTENT_TYPES}


def run(conn, contents, clients, *, surfaces=ALL, at=None, alerts=None):
    alerts = [] if alerts is None else alerts
    return ms.post_stories(
        conn,
        contents,
        surfaces=surfaces,
        clients=clients,
        alert=alerts.append,
        now=Clock(at or LIVE + timedelta(minutes=20)),
    )


# --- config -----------------------------------------------------------------


def test_surfaces_default_photo_is_four_pipeline_and_reel_facebook_story_is_auto():
    got = ms.parse_surfaces(None)
    assert got["photo"] == {s: ms.PIPELINE for s in ms.SURFACES}
    assert got["reel"] == {
        "facebook_feed": ms.PIPELINE,
        "instagram_feed": ms.PIPELINE,
        "facebook_story": ms.AUTO,
        "instagram_story": ms.PIPELINE,
    }


def test_a_type_can_be_a_list_and_a_left_out_type_keeps_its_default():
    got = ms.parse_surfaces({"photo": ["facebook_feed", "facebook_story"]})
    assert got["photo"] == {"facebook_feed": ms.PIPELINE, "facebook_story": ms.PIPELINE}
    assert got["reel"] == ms.DEFAULT_SURFACES["reel"]


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {"photo": []},
        {"photo": ["facebook_feed", "facebok_story"]},
        {"photo": ["facebook_story"]},
        {"photo": ["facebook_feed", "facebook_feed"]},
        {"photo": {"facebook_feed": "auto"}},
        {"reel": {"facebook_feed": "pipeline", "facebook_story": "sometimes"}},
        {"carousel": ["facebook_feed"]},
        "all",
        # Owner, 2026-12-06: every post and reel gets its story on each platform it posts to.
        {"photo": ["facebook_feed", "instagram_feed"]},
        {"reel": ["facebook_feed", "instagram_feed", "facebook_story"]},
        {
            "reel": {
                "facebook_feed": "pipeline",
                "instagram_feed": "pipeline",
                "instagram_story": "pipeline",
            }
        },
    ],
)
def test_surfaces_refuse_a_typo_an_empty_list_an_auto_feed_or_a_story_without_its_feed(raw):
    with pytest.raises(ms.SurfaceConfigError):
        ms.parse_surfaces(raw)


def test_brand_surfaces_reads_the_brand_yaml(tmp_path):
    (tmp_path / "x").mkdir()
    (tmp_path / "x" / "brand.yaml").write_text(
        "surfaces:\n  photo: [facebook_feed, facebook_story]\n"
    )
    assert ms.brand_surfaces("x", tmp_path)["photo"] == {
        "facebook_feed": ms.PIPELINE,
        "facebook_story": ms.PIPELINE,
    }


def test_the_shipped_brand_keeps_the_defaults():
    assert ms.brand_surfaces() == ms.parse_surfaces(None)


@pytest.mark.parametrize("kind", ms.CONTENT_TYPES)
def test_every_post_and_reel_gets_a_facebook_and_an_instagram_story(kind):
    """Owner, 2026-12-06: both stories for every post, every time. ``auto`` counts:
    when Meta's own card does not come, the pipeline posts the story itself."""
    for surfaces in (ms.DEFAULT_SURFACES, ms.brand_surfaces()):
        assert {"facebook_story", "instagram_story"} <= set(surfaces[kind]), kind


# --- one of each ------------------------------------------------------------


def test_each_story_posts_once_and_a_second_pass_asks_nothing(conn):
    fb, ig = StrictClient("facebook"), StrictClient("instagram")
    first = run(conn, [content()], {"facebook": fb, "instagram": ig})
    assert (
        first.posted == 2
        and fb.calls.count("publish_story") == ig.calls.count("publish_story") == 1
    )
    fb2, ig2 = StrictClient("facebook"), StrictClient("instagram")
    second = run(conn, [content()], {"facebook": fb2, "instagram": ig2})
    assert second.posted == 0 and fb2.calls == [] and ig2.calls == []  # recorded mark first


def test_a_story_is_never_posted_before_its_feed_post_is_live(conn):
    fb, ig = StrictClient("facebook"), StrictClient("instagram")
    run(
        conn,
        [content(feed={"facebook": ms.FeedPost("fbreel1", LIVE)})],
        {"facebook": fb, "instagram": ig},
    )
    assert fb.calls.count("publish_story") == 1 and ig.calls == []


def test_a_platform_the_brand_does_not_post_to_is_never_asked(conn):
    fb, ig = StrictClient("facebook"), StrictClient("instagram")
    surfaces = ms.parse_surfaces({"reel": ["facebook_feed", "facebook_story"]})
    run(conn, [content()], {"facebook": fb, "instagram": ig}, surfaces=surfaces)
    assert ig.calls == []


# --- already live, half live, crossposted ------------------------------------


def test_an_auto_shared_story_counts_as_live_and_says_so_once(conn):
    auto = dict(id="fbauto9", created=LIVE + timedelta(seconds=40))
    fb, ig = StrictClient("facebook", stories=[auto]), StrictClient("instagram")
    alerts = []
    result = run(conn, [content()], {"facebook": fb, "instagram": ig}, alerts=alerts)
    assert "publish_story" not in fb.calls and ig.calls.count("publish_story") == 1
    assert result.already_live == 1
    assert len(alerts) == 1 and "META AUTO-SHARE" in alerts[0] and "facebook story" in alerts[0]
    assert ms.recorded(conn, "day-reel-abc", "facebook_story")["state"] == ms.ALREADY_LIVE


def test_half_live_posts_only_the_missing_story(conn):
    fb_story = dict(id="fbs1", created=LIVE - timedelta(hours=5), media_id="fbreel1")
    fb, ig = StrictClient("facebook", stories=[fb_story]), StrictClient("instagram")
    run(conn, [content()], {"facebook": fb, "instagram": ig})
    assert "publish_story" not in fb.calls and ig.calls.count("publish_story") == 1


def test_a_crossposted_feed_copy_is_reported_never_deleted(conn):
    copy = dict(id="fbcopy2", created=LIVE, text=f"{CAPTION} #roadtrip")
    own = dict(id="fbreel1", created=LIVE, text=CAPTION)
    fb, ig = StrictClient("facebook", feed=[own, copy]), StrictClient("instagram")
    alerts = []
    result = run(conn, [content()], {"facebook": fb, "instagram": ig}, alerts=alerts)
    assert any("fbcopy2" in a and "extra facebook feed post" in a for a in alerts)
    assert fb.calls.count("publish_story") == 1  # the story itself still goes once
    run(conn, [content()], {"facebook": fb, "instagram": ig}, alerts=alerts)
    assert sum("fbcopy2" in a for a in alerts) == 1  # pushed once, not every pass
    assert result.alerts


def test_a_story_that_appears_between_reserve_and_claim_is_not_posted_again(conn):
    fb = StrictClient("facebook")
    reads = iter([[], [dict(id="fbmanual", created=LIVE + timedelta(minutes=1))]])
    fb.read_stories = lambda: next(reads)
    run(conn, [content(feed={"facebook": ms.FeedPost("fbreel1", LIVE)})], {"facebook": fb})
    assert "publish_story" not in fb.calls
    assert ms.recorded(conn, "day-reel-abc", "facebook_story")["state"] == ms.ALREADY_LIVE


def test_another_contents_story_is_not_taken_for_this_one(conn):
    ms.init_ledger(conn)
    ms._set(conn, "day-reel-other", "facebook_story", ms.LIVE, "777", "posted", now=LIVE)
    fb = StrictClient("facebook", stories=[dict(id="777", created=LIVE + timedelta(minutes=1))])
    run(conn, [content(feed={"facebook": ms.FeedPost("fbreel1", LIVE)})], {"facebook": fb})
    assert fb.calls.count("publish_story") == 1


# --- lost answers, refusals, containers --------------------------------------


def test_a_lost_answer_is_never_sent_again(conn):
    def boom(client, c):
        raise ConnectionError("reset")

    fb = StrictClient("facebook", publish=boom)
    one = {"facebook": ms.FeedPost("fbreel1", LIVE)}
    run(conn, [content(feed=one)], {"facebook": fb})
    fb2 = StrictClient("facebook")
    result = run(conn, [content(feed=one)], {"facebook": fb2})
    assert "publish_story" not in fb2.calls and "answer was lost" in result.held[0]


def test_a_failed_read_holds_the_story(conn):
    fb = StrictClient("facebook")

    def refused():
        raise RuntimeError("403 code 4")

    fb.read_stories = refused
    result = run(conn, [content(feed={"facebook": ms.FeedPost("fbreel1", LIVE)})], {"facebook": fb})
    assert "publish_story" not in fb.calls and result.held
    assert ms.recorded(conn, "day-reel-abc", "facebook_story") is None


def test_an_instagram_container_resumes_and_publishes_once(conn):
    ig = StrictContainerClient("instagram", ["IN_PROGRESS", "FINISHED"])
    one = {"instagram": ms.FeedPost("igreel1", LIVE)}
    first = run(conn, [content(feed=one)], {"instagram": ig})
    assert first.waiting == 1 and ig.calls.count("start_story") == 1
    later = LIVE + timedelta(hours=1)
    second = run(conn, [content(feed=one)], {"instagram": ig}, at=later)
    assert second.posted == 1 and ig.calls.count("start_story") == 1
    third = run(conn, [content(feed=one)], {"instagram": ig}, at=later)
    assert third.posted == 0 and ig.calls.count("finish_story") == 2


def test_a_feed_post_live_too_long_ago_gets_no_story(conn):
    fb = StrictClient("facebook")
    result = run(conn, [content(feed={"facebook": ms.FeedPost("fbreel1", LIVE)})], {"facebook": fb},
                 at=LIVE + ms.STORY_POST_WINDOW + timedelta(hours=1))  # fmt: skip
    assert fb.calls == [] and result.held


# --- Meta's own story (auto): never posted, checked once ---------------------


def _reel(conn, fb_stories, *, at, alerts=None, read=None):
    fb = StrictClient("facebook", stories=fb_stories)
    if read is not None:
        fb.read_stories = read
    one = {"facebook": ms.FeedPost("fbreel1", LIVE)}
    result = run(conn, [content(feed=one)], {"facebook": fb}, surfaces=ms.parse_surfaces(None),
                 at=at, alerts=alerts)  # fmt: skip
    assert "publish_story" not in fb.calls  # an auto story is never posted
    return result


def test_the_reel_facebook_story_is_facebooks_own_and_one_is_verified(conn):
    card = dict(id="fbcard1", created=LIVE + timedelta(seconds=30))
    alerts = []
    result = _reel(conn, [card], at=LIVE + timedelta(minutes=20), alerts=alerts)
    assert result.already_live == 1 and not alerts
    mark = ms.recorded(conn, "day-reel-abc", "facebook_story")
    assert (mark["state"], mark["post_id"]) == (ms.AUTO_VERIFIED, "fbcard1")


def test_the_reel_facebook_story_waits_while_facebook_may_still_make_it(conn):
    result = _reel(conn, [], at=LIVE + timedelta(minutes=3))
    assert result.waiting == 1 and ms.recorded(conn, "day-reel-abc", "facebook_story") is None


# No card at all is no longer pushed: the pipeline posts it (test_reel_stories_hand_closed.py).
@pytest.mark.parametrize("count", [2])
def test_two_facebook_reel_stories_are_pushed_once(conn, count):
    cards = [dict(id=f"fbcard{i}", created=LIVE + timedelta(minutes=i)) for i in range(count)]
    alerts = []
    _reel(conn, cards, at=LIVE + timedelta(minutes=20), alerts=alerts)
    _reel(conn, cards, at=LIVE + timedelta(minutes=40), alerts=alerts)
    assert len(alerts) == 1 and alerts[0].startswith("META STORY CHECK")
    assert ms.recorded(conn, "day-reel-abc", "facebook_story")["state"] == ms.AUTO_WRONG


def test_an_unreadable_page_story_list_is_retried_then_recorded_auto_unverified(conn):
    def refused():
        raise RuntimeError("403")

    held = _reel(conn, [], at=LIVE + timedelta(minutes=20), read=refused)
    assert ms.recorded(conn, "day-reel-abc", "facebook_story") is None and held.held
    later = _reel(conn, [], at=LIVE + ms.STORY_POST_WINDOW + timedelta(hours=1), read=refused)
    assert ms.recorded(conn, "day-reel-abc", "facebook_story")["state"] == ms.AUTO_UNVERIFIED
    assert "auto, unverified" in later.held[0]


def test_a_crossposted_reel_copy_is_pushed_even_though_facebooks_story_is_its_own(conn):
    copy = dict(id="fbcopy2", created=LIVE + timedelta(minutes=2), text=f"{CAPTION} #roadtrip")
    own = dict(id="fbreel1", created=LIVE, text=CAPTION)
    card = dict(id="fbcard1", created=LIVE + timedelta(seconds=30))
    fb = StrictClient("facebook", stories=[card], feed=[own, copy])
    alerts = []
    one = {"facebook": ms.FeedPost("fbreel1", LIVE)}
    run(conn, [content(feed=one)], {"facebook": fb}, surfaces=ms.parse_surfaces(None),
        at=LIVE + timedelta(minutes=20), alerts=alerts)  # fmt: skip
    assert len(alerts) == 1 and alerts[0].startswith("META AUTO-SHARE: Crossposted copy detected")
    assert "fbcopy2" in alerts[0] and "publish_story" not in fb.calls


# --- a refused access token ---------------------------------------------------


class RefusedTokenError(Exception):
    queue_state = "auth_blocked"


def test_a_refused_token_pauses_the_platform_and_the_story_is_asked_again_once_it_works(conn):
    def refuse(client, _content):
        raise RefusedTokenError("Meta access token expired or revoked; reauthorize")

    fb = StrictClient("facebook", publish=refuse)
    paused = []
    two = [content(kind="photo", key="job-1", image_url="https://x/1.jpg"),
           content(kind="photo", key="job-2", image_url="https://x/2.jpg")]  # fmt: skip
    got = ms.post_stories(
        conn, two, surfaces=ALL, clients={"facebook": fb}, alert=[].append,
        now=Clock(LIVE + timedelta(minutes=20)), pause=lambda p, e: paused.append(p),
    )  # fmt: skip
    assert paused == ["facebook"]
    assert fb.calls.count("publish_story") == 1  # the second content is left alone
    assert got.posted == 0 and any("access token refused" in h for h in got.held)
    assert ms.recorded(conn, "job-1", "facebook_story") is None  # not reserved, not lost

    fb._publish = None  # reauthorized
    got = run(conn, two, {"facebook": fb})
    assert got.posted == 2 and fb.calls.count("publish_story") == 3


def test_a_refused_token_on_a_read_is_no_held_story_but_a_pause(conn):
    class RefusingReads(StrictClient):
        def read_stories(self):
            raise RefusedTokenError("token revoked")

    ig = RefusingReads("instagram")
    paused = []
    got = ms.post_stories(
        conn, [content()], surfaces=ALL, clients={"instagram": ig}, alert=[].append,
        now=Clock(LIVE + timedelta(minutes=20)), pause=lambda p, e: paused.append(p),
    )  # fmt: skip
    assert paused == ["instagram"] and "publish_story" not in ig.calls
    assert ms.recorded(conn, "day-reel-abc", "instagram_story") is None


# --- the pipeline's own posts are never a crossposted copy -------------------


def test_a_reels_own_page_feed_entry_is_not_a_crossposted_copy(conn):
    # A reel posted to a Page shows twice: on /video_reels under its video id and on
    # /posts under a Page post id whose attachment is that video (12-07, asset:7c8ecb51).
    reel = dict(id="fbreel1", created=LIVE, text=CAPTION)
    mirror = dict(id="111_9001", created=LIVE, text=CAPTION, media_id="fbreel1")
    fb = StrictClient("facebook", feed=[reel, mirror])
    alerts = []
    run(conn, [content(feed={"facebook": ms.FeedPost("fbreel1", LIVE)})], {"facebook": fb},
        alerts=alerts)  # fmt: skip
    assert not any("Crossposted" in a for a in alerts)
    assert ms.crossposted_copies(content(), "facebook", [reel, mirror]) == []


def test_another_contents_own_post_is_not_a_crossposted_copy(conn):
    # Two day reels with the same caption (12-04: each flagged the other's reel).
    other = content(key="day-reel-xyz", feed={"facebook": ms.FeedPost("fbreel2", LIVE)})
    one = content(feed={"facebook": ms.FeedPost("fbreel1", LIVE)})
    feed = [dict(id="fbreel1", created=LIVE, text=CAPTION),
            dict(id="fbreel2", created=LIVE, text=CAPTION),
            dict(id="111_9002", created=LIVE, text=CAPTION, media_id="fbreel2")]  # fmt: skip
    alerts = []
    run(conn, [one, other], {"facebook": StrictClient("facebook", feed=feed)}, alerts=alerts)
    assert not any("Crossposted" in a for a in alerts)


def test_a_real_copy_beside_the_own_mirror_is_still_reported(conn):
    feed = [dict(id="fbreel1", created=LIVE, text=CAPTION),
            dict(id="111_9001", created=LIVE, text=CAPTION, media_id="fbreel1"),
            dict(id="fbcopy7", created=LIVE + timedelta(minutes=1), text=CAPTION)]  # fmt: skip
    alerts = []
    run(conn, [content(feed={"facebook": ms.FeedPost("fbreel1", LIVE)})],
        {"facebook": StrictClient("facebook", feed=feed)}, alerts=alerts)  # fmt: skip
    hits = [a for a in alerts if "Crossposted" in a]
    assert len(hits) == 1 and "fbcopy7" in hits[0] and "111_9001" not in hits[0]


def test_the_facebook_feed_read_names_each_posts_attached_video():
    from tests.test_day_reel_four_surfaces_e2e import CREDS, StrictSession
    from gomoveshift.publishing import meta_story_clients as clients_mod

    client = clients_mod.FacebookStoryClient(CREDS, session=StrictSession({}))
    asked = []

    def get(url, params=None, **_):
        asked.append((url.rsplit("/", 1)[-1], params["fields"]))
        if url.endswith("/posts"):
            target = {"data": [{"target": {"id": "1498688848881819"}}]}
            return {"data": [{"id": "111_9001", "message": CAPTION,
                              "created_time": "2026-12-07T19:05:06+0000",
                              "attachments": target}]}  # fmt: skip
        return {"data": []}

    client._get = get
    rows = client.read_feed("video")
    assert ("posts", "id,message,created_time,attachments{target{id}}") in asked
    assert rows[-1]["media_id"] == "1498688848881819"
