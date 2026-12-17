"""Every photo post reaches its platform's story, posted once by the pipeline.

Owner, 2026-12-04: reels and photo posts go to the Facebook and Instagram stories
on every route, and nothing is posted by hand. A photo delivery (Instagram photo
or carousel, Facebook photo, Facebook photo set) runs its ``story=`` step once its
feed post is confirmed; the story ledger posts it once, never twice, reads it back,
asks once more when a request made nothing, and pushes one alert when it fails.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from gomoveshift.publishing import meta_story_clients as clients_mod
from gomoveshift.publishing import meta_surfaces as ms
from gomoveshift.publishing.facebook_photo_client import (
    FeedPostReceipt,
    FeedPostStatus,
    PhotoStatus,
    PhotoUploadReceipt,
)
from gomoveshift.publishing.facebook_photo_delivery import AuthorizedPhoto, FacebookPhotoDelivery
from gomoveshift.publishing.facebook_photo_set_delivery import (
    AuthorizedPhotoSet,
    FacebookPhotoSetDelivery,
)
from gomoveshift.publishing.instagram_photo_delivery import InstagramPhotoDelivery
from gomoveshift.publishing.queue import enqueue, open_queue_db
from tests.test_day_reel_four_surfaces_e2e import CREDS, GRAPH, StrictSession
from tests.test_publishing_instagram_photo import JPEGS, NOW, SHAS, URLS, approval_for, media

HOSTED = "https://gomoveshift.com/media/story-first-photo.jpg"


def _utc():
    return datetime.now(timezone.utc)


class Stories:
    """A story client: ``read_stories`` shows what was posted (unless ``hide``)."""

    def __init__(self, *, made=(), fail=(), hide=False):
        self.made, self.posted, self.fail, self.hide = list(made), [], list(fail), hide

    def read_stories(self):
        return [] if self.hide else list(self.made)

    def read_feed(self, kind):
        return []

    def publish_story(self, content):
        return self._publish(content)

    def _start(self, content):
        if self.fail:
            raise self.fail.pop(0)
        self.posted.append(content)
        return "c1"

    def _publish(self, content):
        if self.fail:
            raise self.fail.pop(0)
        if not isinstance(content, str):
            self.posted.append(content)
        story = {"id": f"s{len(self.made) + 1}", "created": _utc()}
        self.made.append(story)
        return story["id"]


class IgStories(Stories):
    """Instagram's container flow: start, then finish."""

    def start_story(self, content):
        return self._start(content)

    def finish_story(self, container):
        return self._publish(container)


def _row(db, identifier):
    return dict(db.execute("SELECT * FROM deliveries WHERE id=?", (identifier,)).fetchone())


def _instagram(tmp_path, story):
    db = open_queue_db(tmp_path)
    identifier = enqueue(db, "media-bridge-r1", 0, "instagram", "handoff-key")
    ig = Mock(account_id="1784")
    counter = iter(range(100, 200))
    ig.create_carousel_item.side_effect = lambda url: str(next(counter))
    ig.create_carousel.side_effect = lambda children, caption: str(next(counter))
    ig.container_status.return_value = "FINISHED"
    ig.quota_left.return_value = True
    ig.publish.return_value = "900"
    ig.read_media.return_value = media()
    served = dict(zip(URLS, JPEGS))
    delivery = InstagramPhotoDelivery(
        db, ig, authorize=Mock(return_value=approval_for(identifier, 3)),
        fetch=lambda url: served[url], worker_id="w", clock=lambda: NOW,
        sleep=lambda _: None, story=story,
    )  # fmt: skip
    return db, identifier, delivery


def _facebook(tmp_path, story):
    db = open_queue_db(tmp_path)
    identifier = enqueue(db, "media-bridge-r2", 0, "facebook", "queue-plan")
    approval = AuthorizedPhoto(
        delivery_id=identifier, queue_plan_hash="queue-plan", plan_sha256="a" * 64,
        receipt_sha256="b" * 64, nonce="c" * 64, item_index=0, page_id="123",
        caption="Dooneen, Sheep's Head", media_sha256=SHAS[0], jpeg_bytes=JPEGS[0],
        valid_until=NOW + timedelta(minutes=5), published=True, kind="PHOTO",
        timing="immediate", audience="public", media_purpose="publication_master",
    )  # fmt: skip
    fb = Mock(account_id="123")
    fb.upload_photo.return_value = PhotoUploadReceipt("456", "123", SHAS[0], True, "v21.0", None)
    fb.read_status.return_value = PhotoStatus("456", "123_789", "123", True)
    delivery = FacebookPhotoDelivery(
        db, fb, authorize=Mock(return_value=approval), worker_id="w", clock=lambda: NOW,
        story=story,
    )  # fmt: skip
    return db, identifier, delivery


def _facebook_set(tmp_path, story):
    db = open_queue_db(tmp_path)
    identifier = enqueue(db, "media-bridge-r3", 0, "facebook", "handoff-key")
    approval = AuthorizedPhotoSet(
        delivery_id=identifier, queue_plan_hash="handoff-key", plan_sha256="a" * 64,
        receipt_sha256="b" * 64, nonce="c" * 64, page_id="123", caption="Walked to the point",
        media_sha256s=SHAS, jpegs=JPEGS, valid_until=NOW + timedelta(minutes=5),
        kind="PHOTO_SET", timing="immediate", audience="public",
        media_purpose="publication_master",
    )  # fmt: skip
    fb = Mock(account_id="123")
    counter = iter(range(100, 200))
    fb.upload_photo.side_effect = lambda data, **kw: PhotoUploadReceipt(
        str(next(counter)), "123", kw["expected_sha256"], False, "v21.0", None
    )
    fb.create_feed_post.side_effect = lambda message, ids: FeedPostReceipt(
        "123_777", "123", tuple(ids), "v21.0", None
    )
    fb.read_feed_post.return_value = FeedPostStatus("123_777", "123", True)
    delivery = FacebookPhotoSetDelivery(
        db, fb, authorize=Mock(return_value=approval), worker_id="w", clock=lambda: NOW,
        story=story,
    )  # fmt: skip
    return db, identifier, delivery


ROUTES = {
    # route: (builder, platform, story client kind, feed post id the story keys on, photo)
    "instagram_photo": (_instagram, "instagram", IgStories, "900", URLS[0]),
    "facebook_photo": (_facebook, "facebook", Stories, "123_789", HOSTED),
    "facebook_photo_set": (_facebook_set, "facebook", Stories, "123_777", HOSTED),
}


@pytest.mark.parametrize("route", sorted(ROUTES))
def test_every_photo_route_posts_its_story_once_and_never_twice(tmp_path, route):
    build, platform, kind, post_id, photo = ROUTES[route]
    stories, alerts, steps = kind(), [], []
    db = open_queue_db(tmp_path)
    step = ms.photo_story_step(
        db, platform, client=stories, alert=alerts.append, image_url=lambda row: HOSTED
    )

    def spy(row, request, post_id=""):
        steps.append(post_id or row["platform_post_id"])
        return step(row, request, post_id)

    db, identifier, delivery = build(tmp_path, spy)
    delivery.deliver(_row(db, identifier))
    assert _row(db, identifier)["status"] == "published"
    assert steps == [post_id], "the step runs once, after the feed post is confirmed"
    assert [(c.kind, c.image_url) for c in stories.posted] == [("photo", photo)]
    key = _row(db, identifier)["project_name"]
    mark = ms.recorded(db, key, ms.STORY[platform])
    assert (mark["state"], mark["source"]) == (ms.LIVE, ms.VERIFIED)

    delivery.deliver(_row(db, identifier))  # already published: nothing more
    step(_row(db, identifier), {"caption": "x"}, post_id)  # a later pass: the ledger says done
    assert len(stories.posted) == 1 and not alerts


def test_a_story_step_that_fails_never_changes_the_delivery(tmp_path):
    def broken(row, request, post_id=""):
        raise RuntimeError("story service down")

    db, identifier, delivery = _facebook(tmp_path, broken)
    delivery.deliver(_row(db, identifier))
    assert _row(db, identifier)["status"] == "published"


def test_no_story_before_the_feed_post_is_confirmed(tmp_path):
    db, stories = open_queue_db(tmp_path), Stories()
    step = ms.photo_story_step(db, "facebook", client=stories, alert=print)
    result = step({"project_name": "media-bridge-r9", "platform_post_id": None}, {})
    assert stories.posted == [] and "not confirmed" in result.held[0]


def test_a_story_meta_made_by_itself_is_never_doubled(tmp_path):
    db, alerts = open_queue_db(tmp_path), []
    live = _utc() - timedelta(minutes=1)
    stories = Stories(made=[{"id": "meta-own", "created": live}])
    step = ms.photo_story_step(
        db, "facebook", client=stories, alert=alerts.append, image_url=lambda r: HOSTED
    )
    row = {"project_name": "media-bridge-r4", "platform_post_id": "123_5"}
    result = step({**row, "published_at": live.isoformat()}, {"caption": "x"})
    assert stories.posted == [] and result.already_live == 1
    assert len(alerts) == 1 and "auto-share" in alerts[0].lower()


def _content(kind="photo", seconds=None, minutes=1):
    live = _utc() - timedelta(minutes=minutes)
    return ms.Content(
        key="media-bridge-r5", kind=kind, feed={"facebook": ms.FeedPost("123_5", live)},
        image_url=HOSTED, video_seconds=seconds,
    )  # fmt: skip


def _post(db, content, client, alerts, now=_utc):
    return ms.post_stories(
        db, [content], surfaces=ms.parse_surfaces(None), clients={"facebook": client},
        alert=alerts.append, now=now,
    )  # fmt: skip


def test_a_request_that_made_nothing_is_asked_once_more(tmp_path):
    db, alerts = open_queue_db(tmp_path), []
    stories = Stories(fail=[ms.StoryNotSentError("upload failed")])
    result = _post(db, _content(), stories, alerts)
    assert len(stories.posted) == 1 and result.posted == 1 and not alerts
    assert any("asked once more" in h for h in result.held)


def test_a_story_that_fails_twice_is_one_alert(tmp_path):
    db, alerts = open_queue_db(tmp_path), []
    stories = Stories(fail=[ms.StoryNotSentError("upload failed")] * 2)
    _post(db, _content(), stories, alerts)
    assert stories.posted == [] and len(alerts) == 1
    assert alerts[0].startswith(ms.FAILED_PREFIX) and "failed twice" in alerts[0]
    assert ms.recorded(db, "media-bridge-r5", "facebook_story") is None  # asked again next pass


def test_a_posted_story_that_never_reads_back_is_one_alert(tmp_path):
    db, alerts = open_queue_db(tmp_path), []
    stories = Stories(hide=True)
    result = _post(db, _content(), stories, alerts)
    assert result.posted == 1 and result.waiting == 1 and not alerts
    later = lambda: _utc() + ms.VERIFY_WINDOW  # noqa: E731
    _post(db, _content(), stories, alerts, now=later)
    _post(db, _content(), stories, alerts, now=later)
    assert len(stories.posted) == 1, "never posted again"
    assert len(alerts) == 1 and "does not read back" in alerts[0]


def test_a_reel_over_sixty_seconds_without_metas_card_is_an_alert(tmp_path):
    """The reel's Facebook story is Meta's own card; past the grace with none, the
    pipeline posts it, and a Page video story longer than 60 s is refused: one alert,
    nothing sent."""
    db, alerts, empty = open_queue_db(tmp_path), [], {"data": []}
    session = StrictSession(
        {
            ("GET", f"{GRAPH}/111/stories"): [empty] * 3,
            ("GET", f"{GRAPH}/111/video_reels"): [empty],
            ("GET", f"{GRAPH}/111/posts"): [empty],
        }
    )
    client = clients_mod.FacebookStoryClient(CREDS, session=session)
    _post(db, _content("video", 75.0, minutes=20), client, alerts)
    assert all(method == "GET" for method, _ in session.sent)
    assert len(alerts) == 1 and alerts[0].startswith(ms.FAILED_PREFIX) and "60" in alerts[0]
    assert ms.recorded(db, "media-bridge-r5", "facebook_story")["state"] == ms.REFUSED


def test_every_content_type_lists_both_stories_and_youtube_has_none():
    defaults = ms.parse_surfaces(None)
    for kind in ms.CONTENT_TYPES:
        assert {"facebook_story", "instagram_story"} <= set(defaults[kind]), kind
    assert defaults["photo"]["facebook_story"] == defaults["photo"]["instagram_story"] == "pipeline"
    assert set(ms.STORY) == {"facebook", "instagram"}


def _published(tmp_path, platform="facebook"):
    db = open_queue_db(tmp_path)
    identifier = enqueue(db, "media-bridge-r6", 0, platform, "plan")
    db.execute(
        "UPDATE deliveries SET status='published', platform_post_id='123_6', published_at=? "
        "WHERE id=?",
        ((_utc() - timedelta(minutes=5)).isoformat(), identifier),
    )
    db.commit()
    db.close()
    return SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path)))


def _share(config, stories, apply=False, alerts=None):
    from gomoveshift.cli.handlers.meta_stories import cmd_share_story

    args = SimpleNamespace(
        project="media-bridge-r6", platform="facebook", image_url=HOSTED, apply=apply
    )
    return cmd_share_story(args, config, client=stories, alert=(alerts or []).append)


def test_share_story_is_a_dry_run_by_default(tmp_path, capsys, monkeypatch):
    from gomoveshift.cli.parser import _build_parser

    args = _build_parser().parse_args(
        ["queue", "share-story", "--project", "media-bridge-r6", "--platform", "facebook"]
    )
    assert args.apply is False
    config, stories = _published(tmp_path), Stories()
    assert _share(config, stories) == 0
    assert stories.posted == [] and "dry run" in capsys.readouterr().out
    db = open_queue_db(tmp_path)
    assert ms.recorded(db, "media-bridge-r6", "facebook_story") is None


def test_share_story_posts_once_and_never_doubles(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("gomoveshift.operator_hold.publish_hold", lambda *a, **k: None)
    config, stories = _published(tmp_path), Stories()
    assert _share(config, stories, apply=True) == 0
    assert [c.image_url for c in stories.posted] == [HOSTED]
    assert _share(config, stories, apply=True) == 0
    assert len(stories.posted) == 1 and "nothing posted" in capsys.readouterr().out.splitlines()[-1]


def test_share_story_finds_a_story_already_there(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("gomoveshift.operator_hold.publish_hold", lambda *a, **k: None)
    config = _published(tmp_path)
    stories = Stories(made=[{"id": "meta-own", "media_id": "123_6", "created": _utc()}])
    assert _share(config, stories, apply=True) == 0
    assert stories.posted == [] and "already live (meta-own)" in capsys.readouterr().out


# --- the recurring story pass (dispatch-queue) carries photo stories, as reels ------


def _pass(db, stories, alerts, platform="facebook"):
    """One recurring story pass, as each dispatch-queue drain runs it."""
    from gomoveshift.cli.handlers import dispatch_queue

    return dispatch_queue._post_reel_stories(
        db, None, (platform,), clients={platform: stories}, alert=alerts.append,
        surfaces=ms.parse_surfaces(None),
    )  # fmt: skip


def _photo_step(db, stories, alerts, minutes=5, key="media-bridge-r7"):
    """A Facebook photo post confirmed ``minutes`` ago, its delivery-time story step run."""
    step = ms.photo_story_step(
        db, "facebook", client=stories, alert=alerts.append, image_url=lambda r: HOSTED
    )
    live = (_utc() - timedelta(minutes=minutes)).isoformat()
    row = {"project_name": key, "platform_post_id": "123_7", "published_at": live}
    return step(row, {"caption": "Walked out to Dooneen pier"})


def _age(db, table, minutes):
    """Move a ledger's times back, as if ``minutes`` had passed."""
    column = "live_at" if table == "meta_story_photos" else "noted_at"
    then = (_utc() - timedelta(minutes=minutes)).isoformat()
    db.execute(f"UPDATE {table} SET {column}=?", (then,))  # noqa: S608 -- fixed names
    db.commit()


@pytest.fixture(autouse=True)
def _no_hold(monkeypatch):
    monkeypatch.setattr("gomoveshift.operator_hold.publish_hold", lambda *a, **k: None)


def test_a_photo_story_that_never_reads_back_is_alerted_by_the_recurring_pass(tmp_path):
    db, alerts, stories = open_queue_db(tmp_path), [], Stories(hide=True)
    first = _photo_step(db, stories, alerts)
    assert first.posted == 1 and first.waiting == 1 and not alerts
    assert _pass(db, stories, alerts).waiting == 1 and not alerts  # under 30 minutes
    _age(db, "meta_surface_posts", 31)
    _pass(db, stories, alerts)
    _pass(db, stories, alerts)
    assert len(stories.posted) == 1, "never posted twice"
    assert len(alerts) == 1 and alerts[0].startswith(ms.FAILED_PREFIX)
    assert "does not read back" in alerts[0]


def test_a_photo_story_read_back_late_is_verified_by_the_recurring_pass(tmp_path):
    db, alerts, stories = open_queue_db(tmp_path), [], Stories(hide=True)
    _photo_step(db, stories, alerts)
    stories.hide = False
    _pass(db, stories, alerts)
    mark = ms.recorded(db, "media-bridge-r7", "facebook_story")
    assert (mark["state"], mark["source"]) == (ms.LIVE, ms.VERIFIED) and not alerts
    assert len(stories.posted) == 1


def test_a_photo_story_that_failed_twice_is_asked_again_on_the_next_pass(tmp_path):
    db, alerts = open_queue_db(tmp_path), []
    stories = Stories(fail=[ms.StoryNotSentError("upload failed")] * 2)
    _photo_step(db, stories, alerts)
    assert stories.posted == [] and len(alerts) == 1
    assert "failed twice; asked again on the next story pass" in alerts[0]
    _pass(db, stories, alerts)  # what the alert says happens
    assert [c.image_url for c in stories.posted] == [HOSTED], "the recorded photo address"
    _pass(db, stories, alerts)
    assert len(stories.posted) == 1 and len(alerts) == 1


def test_a_photo_story_step_that_raises_is_retried_once_then_alerted(tmp_path):
    db, alerts = open_queue_db(tmp_path), []

    class Broken(Stories):
        def read_stories(self):
            raise RuntimeError("stories read failed")

    broken = Broken()
    first = _photo_step(db, broken, alerts)
    assert any("asked again on the next story pass" in h for h in first.held) and not alerts
    _pass(db, broken, alerts)  # the one retry fails too: one alert
    _pass(db, broken, alerts)
    assert broken.posted == [] and len(alerts) == 1
    assert alerts[0].startswith(ms.FAILED_PREFIX) and "failed twice in a row" in alerts[0]
    _pass(db, Stories(), alerts)  # it works again: posted once
    assert ms.recorded(db, "media-bridge-r7", "facebook_story")["state"] == ms.LIVE


def test_a_settled_photo_story_costs_the_recurring_pass_no_request(tmp_path):
    db, alerts, stories = open_queue_db(tmp_path), [], Stories()
    _photo_step(db, stories, alerts)

    class Strict(Stories):
        def read_stories(self):
            raise AssertionError("a settled story is never read again")

        publish_story = read_feed = read_stories

    _pass(db, Strict(), alerts)
    assert not alerts and len(stories.posted) == 1


def test_a_photo_post_past_the_story_lifetime_leaves_the_recurring_pass(tmp_path):
    db, alerts, stories = open_queue_db(tmp_path), [], Stories(hide=True)
    _photo_step(db, stories, alerts)
    _age(db, "meta_story_photos", ms.STORY_LIFETIME // timedelta(minutes=1) + 1)
    assert ms.photo_contents(db, _utc()) == []
    assert _pass(db, stories, alerts) is None and not alerts


def test_a_story_container_that_never_finishes_is_one_alert(tmp_path):
    db, alerts = open_queue_db(tmp_path), []

    class Stuck(IgStories):
        def finish_story(self, container):
            raise ms.StoryPendingError(container)

    stuck, content = Stuck(), _content()
    content = ms.Content(
        key=content.key, kind="photo", feed={"instagram": content.feed["facebook"]},
        image_url=HOSTED,
    )  # fmt: skip
    for hour in range(ms.CONTAINER_TRIES + 2):  # an hourly pass, past each retry time
        ms.post_stories(
            db, [content], surfaces=ms.parse_surfaces(None), clients={"instagram": stuck},
            alert=alerts.append, now=lambda h=hour: _utc() + timedelta(hours=h),
        )  # fmt: skip
    assert ms.recorded(db, content.key, "instagram_story")["state"] == ms.REFUSED
    assert len(alerts) == 1 and "never finished" in alerts[0]


def test_a_lost_story_answer_that_never_reads_back_is_one_alert(tmp_path):
    db, alerts = open_queue_db(tmp_path), []

    class Lost(Stories):
        def publish_story(self, content):
            raise TimeoutError("read timed out")

    lost = Lost()
    _post(db, _content(), lost, alerts)
    _post(db, _content(), lost, alerts)
    assert ms.recorded(db, "media-bridge-r5", "facebook_story")["state"] == ms.UNCONFIRMED
    assert len(alerts) == 1 and "answer was lost" in alerts[0]
