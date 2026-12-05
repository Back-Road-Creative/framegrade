"""A reel the media bridge delivers reaches its stories as a photo post does.

Owner, 2026-12-04: reels and photo posts go to the Facebook and Instagram stories
automatically, never by hand. The bridge's reels go out through
``FacebookReelDelivery``; its ``story=`` step (``meta_surfaces.reel_story_step``)
runs once the reel is confirmed published and records it for the recurring story
pass (``meta_surfaces.reel_contents``). A reel's Facebook story is Meta's own
card: checked, and posted from the reel's own file only when none came; the
ledger posts it once, never twice, and a failure is one alert.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from gomoveshift.publishing import meta_story_clients as clients_mod
from gomoveshift.publishing import meta_surfaces as ms
from gomoveshift.publishing.facebook_adapter import UploadHandle
from gomoveshift.publishing.facebook_reel_delivery import AuthorizedReel, FacebookReelDelivery
from gomoveshift.publishing.queue import enqueue, open_queue_db
from tests.test_day_reel_four_surfaces_e2e import CREDS, GRAPH, StrictSession

VIDEO = b"exact-approved-reel-bytes"
SHA = hashlib.sha256(VIDEO).hexdigest()
CAPTION = "Walked out the Sheep's Head to the lighthouse at dusk"
SECONDS = 24.0


def _utc():
    return datetime.now(timezone.utc)


class Stories:
    """A Facebook story client: ``read_stories`` shows what is on the Page."""

    def __init__(self, *, made=(), fail=()):
        self.made, self.posted, self.fail, self.reads = list(made), [], list(fail), 0

    def read_stories(self):
        self.reads += 1
        return list(self.made)

    def read_feed(self, kind):
        return []

    def publish_story(self, content):
        if self.fail:
            raise self.fail.pop(0)
        self.posted.append(content)
        story = {"id": f"s{len(self.made) + 1}", "created": _utc()}
        self.made.append(story)
        return story["id"]


def _delivery(tmp_path, story, clock):
    """A queued bridge reel (``media-bridge-<id>``) and its reel delivery."""
    db = open_queue_db(tmp_path)
    from gomoveshift.publishing.facebook_reel_delivery import init_reel_ledger

    init_reel_ledger(db)
    identifier = enqueue(db, "media-bridge-r1", 0, "facebook", "handoff-key")
    proof = AuthorizedReel(
        delivery_id=identifier, plan_sha256="a" * 64, receipt_sha256="b" * 64,
        nonce="c" * 64, item_index=0, page_id="123", caption=CAPTION, media_sha256=SHA,
        video_bytes=VIDEO, not_before=clock() - timedelta(seconds=1),
        not_after=clock() + timedelta(minutes=10), valid_until=clock() + timedelta(minutes=5),
        kind="VIDEO", audience="public", media_purpose="publication_master",
    )  # fmt: skip
    client = Mock(account_id="123")
    client.start_upload.return_value = UploadHandle("456", "https://rupload.facebook.com/456")
    client.finish_upload.return_value = {"video_id": "456", "success": True}
    delivery = FacebookReelDelivery(
        db, client, authorize=Mock(return_value=proof), clock=clock, story=story
    )
    return db, identifier, delivery


def _video(tmp_path, data=VIDEO):
    path = tmp_path / "reel.mp4"
    path.write_bytes(data)
    return lambda row: (path, SECONDS)


def _pass(db, client, alerts, now):
    """The bridge's recurring story pass over its own queue."""
    return ms.post_stories(
        db, ms.reel_contents(db, now()), surfaces=ms.parse_surfaces(None),
        clients={"facebook": client}, alert=alerts.append, now=now,
    )  # fmt: skip


def test_a_bridge_reel_gets_its_facebook_story_once_and_never_twice(tmp_path):
    """Meta's card does not come within the grace: the reel's own file is posted
    once as the Page's video story, read back, and never posted again."""
    clock = [_utc()]
    now = lambda: clock[0]  # noqa: E731
    stories, alerts, steps = Stories(), [], []
    db = open_queue_db(tmp_path)
    step = ms.reel_story_step(
        db, "facebook", client=stories, alert=alerts.append, video=_video(tmp_path),
        surfaces=ms.parse_surfaces(None), now=now,
    )  # fmt: skip

    def spy(row, request, post_id=""):
        steps.append((row["project_name"], post_id, request["media_sha256"]))
        return step(row, request, post_id)

    db, identifier, delivery = _delivery(tmp_path, spy, now)
    receipt = delivery.deliver(identifier)
    assert receipt.video_id == "456"
    assert steps == [("media-bridge-r1", "456", SHA)], "the step runs once, when confirmed"
    assert stories.posted == [] and stories.reads == 1, "Meta's own card may still come"
    [enrolled] = ms.reel_contents(db, now())
    assert (enrolled.key, enrolled.kind, enrolled.feed["facebook"].post_id) == (
        "media-bridge-r1", "video", "456",
    )  # fmt: skip
    assert (enrolled.video_seconds, enrolled.video_sha256) == (SECONDS, SHA)

    clock[0] += ms.AUTO_SHARE_WINDOW + timedelta(minutes=1)
    result = _pass(db, stories, alerts, now)
    assert result.posted == 1 and not alerts
    [posted] = stories.posted
    assert posted.kind == "video" and posted.video_path.read_bytes() == VIDEO
    mark = ms.recorded(db, "media-bridge-r1", "facebook_story")
    assert (mark["state"], mark["source"]) == (ms.LIVE, ms.VERIFIED)

    assert delivery.deliver(identifier).video_id == "456"  # already published: no step
    _pass(db, stories, alerts, now)  # a later pass: the ledger says done
    assert len(steps) == 1 and len(stories.posted) == 1 and not alerts


def test_metas_own_reel_card_is_recorded_and_nothing_is_posted(tmp_path):
    clock = [_utc()]
    now = lambda: clock[0]  # noqa: E731
    card = {"id": "meta-card", "media_id": "456", "created": clock[0]}
    stories, alerts = Stories(made=[card]), []
    db = open_queue_db(tmp_path)
    step = ms.reel_story_step(
        db, "facebook", client=stories, alert=alerts.append, video=_video(tmp_path),
        surfaces=ms.parse_surfaces(None), now=now,
    )  # fmt: skip
    db, identifier, delivery = _delivery(tmp_path, step, now)
    delivery.deliver(identifier)
    clock[0] += ms.AUTO_SHARE_WINDOW
    _pass(db, stories, alerts, now)
    mark = ms.recorded(db, "media-bridge-r1", "facebook_story")
    assert (mark["state"], mark["post_id"]) == (ms.AUTO_VERIFIED, "meta-card")
    assert stories.posted == [] and not alerts


def test_a_story_step_that_fails_never_changes_the_reel(tmp_path):
    def broken(row, request, post_id=""):
        raise RuntimeError("story service down")

    db, identifier, delivery = _delivery(tmp_path, broken, _utc)
    assert delivery.deliver(identifier).evidence == "finish_confirmed"
    assert delivery.deliver(identifier).video_id == "456"


def test_a_reel_file_changed_since_approval_is_refused_once_with_one_alert(tmp_path):
    """The real Page story client reads the file first: bytes that no longer match
    the approved reel are never sent; one alert, and no later pass asks again."""
    clock = [_utc()]
    now = lambda: clock[0]  # noqa: E731
    empty = {"data": []}
    session = StrictSession(
        {
            ("GET", f"{GRAPH}/111/stories"): [empty] * 4,
            ("GET", f"{GRAPH}/111/video_reels"): [empty],
            ("GET", f"{GRAPH}/111/posts"): [empty],
        }
    )
    client, alerts = clients_mod.FacebookStoryClient(CREDS, session=session), []
    db = open_queue_db(tmp_path)
    step = ms.reel_story_step(
        db, "facebook", client=client, alert=alerts.append,
        video=_video(tmp_path, b"a different file"), surfaces=ms.parse_surfaces(None), now=now,
    )  # fmt: skip
    db, identifier, delivery = _delivery(tmp_path, step, now)
    delivery.deliver(identifier)
    clock[0] += ms.AUTO_SHARE_WINDOW + timedelta(minutes=1)
    _pass(db, client, alerts, now)
    _pass(db, client, alerts, now)
    assert all(method == "GET" for method, _ in session.sent), "nothing was posted"
    mark = ms.recorded(db, "media-bridge-r1", "facebook_story")
    assert mark["state"] == ms.REFUSED and "no longer matches" in mark["source"]
    assert len(alerts) == 1 and alerts[0].startswith(ms.FAILED_PREFIX)


@pytest.mark.parametrize("kind", ["facebook", "instagram"])
def test_a_reel_without_its_file_is_refused_before_any_request(kind):
    session = StrictSession({})  # any request at all fails the test
    maker = {
        "facebook": clients_mod.FacebookStoryClient,
        "instagram": clients_mod.InstagramStoryClient,
    }
    client = maker[kind](CREDS, session=session)
    content = ms.Content(
        key="media-bridge-r2", kind="video", feed={kind: ms.FeedPost("789", _utc())},
        video_seconds=SECONDS,
    )  # fmt: skip
    with pytest.raises(ms.StoryNotSentError) as refused:
        client.publish_story(content) if kind == "facebook" else client.start_story(content)
    assert refused.value.permanent and "video file" in str(refused.value)
    assert session.sent == []


def test_a_failed_video_story_twice_is_one_alert_and_asked_again_next_pass(tmp_path):
    clock = [_utc()]
    now = lambda: clock[0]  # noqa: E731
    stories, alerts = Stories(fail=[ms.StoryNotSentError("video story upload failed")] * 2), []
    db = open_queue_db(tmp_path)
    step = ms.reel_story_step(
        db, "facebook", client=stories, alert=alerts.append, video=_video(tmp_path),
        surfaces=ms.parse_surfaces(None), now=now,
    )  # fmt: skip
    db, identifier, delivery = _delivery(tmp_path, step, now)
    delivery.deliver(identifier)
    clock[0] += ms.AUTO_SHARE_WINDOW + timedelta(minutes=1)
    _pass(db, stories, alerts, now)
    assert stories.posted == [] and len(alerts) == 1 and "failed twice" in alerts[0]
    assert ms.recorded(db, "media-bridge-r1", "facebook_story") is None
    _pass(db, stories, alerts, now)  # what the alert says happens
    assert len(stories.posted) == 1 and len(alerts) == 1


def test_a_reel_past_the_story_lifetime_leaves_the_recurring_pass(tmp_path):
    db = open_queue_db(tmp_path)
    live = _utc() - ms.STORY_LIFETIME - timedelta(minutes=1)
    content = ms.Content(
        key="media-bridge-r3", kind="video", feed={"facebook": ms.FeedPost("1", live)}
    )
    ms.enroll_reel(db, content, "facebook", _utc())
    assert ms.reel_contents(db, _utc()) == []


def test_a_later_enrollment_keeps_the_reel_file_already_known(tmp_path):
    db, live = open_queue_db(tmp_path), _utc()
    known = ms.Content(
        key="media-bridge-r4", kind="video", feed={"facebook": ms.FeedPost("1", live)},
        video_path=tmp_path / "reel.mp4", video_seconds=SECONDS, video_sha256=SHA,
    )  # fmt: skip
    ms.enroll_reel(db, known, "facebook", live)
    bare = ms.Content(
        key="media-bridge-r4", kind="video", feed={"facebook": ms.FeedPost("1", live)}
    )
    ms.enroll_reel(db, bare, "facebook", live)
    [again] = ms.reel_contents(db, live)
    assert (again.video_path, again.video_seconds, again.video_sha256) == (
        tmp_path / "reel.mp4", SECONDS, SHA,
    )  # fmt: skip
