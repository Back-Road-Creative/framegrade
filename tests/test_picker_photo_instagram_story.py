"""A photo posted to the Facebook feed alone (a Picker photo) gets its Instagram story too.

Owner, 2026-12-05: every post goes to the Facebook and Instagram stories, every
time. A media-bridge Picker photo is posted to the Facebook feed only. Its
Instagram story needs no Instagram feed post: it is authorized by the confirmed
Facebook photo post and shows that photo's public Facebook copy. Meta's image
``STORIES`` container takes only a public ``image_url`` (resumable upload is
video only), so right before the container is made the story reads the photo's
largest stored copy (Graph Photo ``images``) and accepts it only on Facebook's
CDN. Over strict fake HTTP sessions that fail on any request they were not
scripted for, these tests pin the exact requests, that Instagram's feed is
never posted to, that a refusal or failure is said once and never asked again
in the same pass, that a publish with no answer is only read back, and that the
Facebook post and its story are never touched by an Instagram failure.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import pytest
import requests

from gomoveshift.publishing import meta_story_clients as clients_mod
from gomoveshift.publishing import meta_surfaces as ms
from gomoveshift.publishing.queue import open_queue_db
from tests.test_day_reel_four_surfaces_e2e import CREDS, GRAPH, Response
from tests.test_picker_photo_story_upload import Recording

JPEG = b"\xff\xd8\xff\xe0" + b"picker photo" * 64 + b"\xff\xd9"
SHA = hashlib.sha256(JPEG).hexdigest()
EMPTY = {"data": []}
CDN = "https://scontent-dub4-1.xx.fbcdn.net/v/t39.30808-6/900_n.jpg?stp=dst-jpg&oh=abc&oe=6751"
SMALL = "https://scontent-dub4-1.xx.fbcdn.net/v/t39.30808-6/900_s.jpg?oh=def&oe=6751"
IMAGES = {
    "id": "900",
    "images": [
        {"height": 720, "width": 540, "source": SMALL},
        {"height": 2048, "width": 1536, "source": CDN},
    ],
}
FB_STORY, IG_STORY = "8080", "1801"


def _utc():
    return datetime.now(timezone.utc)


def _session(**change):
    answers = {
        ("GET", f"{GRAPH}/111/stories"): [EMPTY, EMPTY, {"data": [{"post_id": FB_STORY}]}],
        ("GET", f"{GRAPH}/111/posts"): [EMPTY] * 2,
        ("POST", f"{GRAPH}/111/photos"): [{"id": "5150"}],
        ("POST", f"{GRAPH}/111/photo_stories"): [{"success": True, "post_id": FB_STORY}],
        ("GET", f"{GRAPH}/222/stories"): [EMPTY, EMPTY, {"data": [{"id": IG_STORY}]}],
        ("GET", f"{GRAPH}/222/media"): [EMPTY] * 2,
        ("GET", f"{GRAPH}/900"): [IMAGES],
        ("POST", f"{GRAPH}/222/media"): [{"id": "c9"}],
        ("GET", f"{GRAPH}/c9"): [{"status_code": "FINISHED", "id": "c9"}],
        ("GET", f"{GRAPH}/222/content_publishing_limit"): [
            {"data": [{"quota_usage": 3, "config": {"quota_total": 100}}]}
        ],
        ("POST", f"{GRAPH}/222/media_publish"): [{"id": IG_STORY}],
    }
    for key, value in change.items():
        method, _, path = key.partition("_")
        answers[(method, f"{GRAPH}/{path}")] = list(value)
    return Recording(answers)


def _row(key="media-bridge-p1", minutes=2):
    live = (_utc() - timedelta(minutes=minutes)).isoformat()
    return {
        "id": 1, "project_name": key, "platform_post_id": "111_900", "published_at": live,
        "upload_kind": "facebook_page_photo", "platform_upload_id": "900",
    }  # fmt: skip


def _step(db, session, alerts, tmp_path, now=_utc):
    path = tmp_path / "picker.jpg"
    path.write_bytes(JPEG)
    return ms.photo_story_step(
        db, "facebook",
        client=clients_mod.FacebookStoryClient(CREDS, session=session),
        instagram_client=clients_mod.InstagramStoryClient(CREDS, session=session),
        alert=alerts.append, image_file=lambda row: path,
        surfaces=ms.parse_surfaces(None), now=now,
    )  # fmt: skip


def _request():
    return {"caption": "Picked from Google Photos on the coast road", "media_sha256": SHA}


def _pass(db, session, alerts, now=_utc):
    clients = {
        "facebook": clients_mod.FacebookStoryClient(CREDS, session=session),
        "instagram": clients_mod.InstagramStoryClient(CREDS, session=session),
    }
    return ms.post_stories(
        db, ms.photo_contents(db, now()), surfaces=ms.parse_surfaces(None), clients=clients,
        alert=alerts.append, now=now,
    )  # fmt: skip


def _ig_posts(session):
    return [(url, kw) for url, kw in session.posts() if "/222/" in url]


def _never_an_instagram_feed_post(session):
    """Only a STORIES container and its publish: never a feed photo or carousel."""
    for url, kw in _ig_posts(session):
        if url.endswith("/222/media"):
            assert kw["data"]["media_type"] == "STORIES", kw["data"]
        else:
            assert url.endswith("/222/media_publish"), url


def test_a_picker_photo_gets_both_stories_after_its_facebook_post(tmp_path):
    db, alerts, session = open_queue_db(tmp_path), [], _session()
    result = _step(db, session, alerts, tmp_path)(_row(), _request())
    assert result.posted == 2 and not alerts, (result.held, alerts)
    for surface, story in (("facebook_story", FB_STORY), ("instagram_story", IG_STORY)):
        mark = ms.recorded(db, "media-bridge-p1", surface)
        assert (mark["state"], mark["post_id"], mark["source"]) == (ms.LIVE, story, ms.VERIFIED)
    ((container, kw), (publish, publish_kw)) = _ig_posts(session)
    assert container == f"{GRAPH}/222/media"
    assert kw["data"] == {"media_type": "STORIES", "image_url": CDN, "access_token": "tok"}
    assert publish_kw["data"] == {"creation_id": "c9", "access_token": "tok"}
    read = [kw for m, url, kw in session.sent if url == f"{GRAPH}/900"]
    assert read == [
        {"params": {"fields": "images", "access_token": "tok"}, "timeout": read[0]["timeout"]}
    ]
    _never_an_instagram_feed_post(session)
    # The Facebook story went first and is the bytes upload of #880, untouched.
    first_post = session.posts()[0][0]
    assert first_post == f"{GRAPH}/111/photos"


def test_the_recurring_pass_knows_the_copy_and_sends_nothing_more(tmp_path):
    db, alerts, session = open_queue_db(tmp_path), [], _session()
    _step(db, session, alerts, tmp_path)(_row(), _request())
    contents = {c.feed and next(iter(c.feed)): c for c in ms.photo_contents(db, _utc())}
    copy = contents["instagram"]
    assert (copy.story_from, copy.source_photo_id, copy.image_sha256) == ("facebook", "900", SHA)
    assert copy.feed["instagram"].post_id == "111_900" and copy.image_url is None
    sent = len(session.posts())
    _pass(db, session, alerts)
    _pass(db, session, alerts)
    assert len(session.posts()) == sent and not alerts


@pytest.mark.parametrize(
    "source",
    [
        "https://gomoveshift.com/photo.jpg",
        "https://fbcdn.net.example.com/x.jpg",
        "https://lookaside.fbsbx.com/x.jpg",
        "http://scontent.xx.fbcdn.net/x.jpg",
        "https://scontent.xx.fbcdn.net:8443/x.jpg",
        "https://user@scontent.xx.fbcdn.net/x.jpg",
        "https://scontent.xx.fbcdn.net/x y.jpg",
        "https://xfbcdn.net/x.jpg",
    ],
)
def test_a_copy_off_facebooks_cdn_is_refused_for_good_with_one_alert(tmp_path, source):
    images = {"images": [{"height": 2048, "width": 1536, "source": source}]}
    db, alerts, session = open_queue_db(tmp_path), [], _session(GET_900=[images])
    _step(db, session, alerts, tmp_path)(_row(), _request())
    _pass(db, session, alerts)
    assert _ig_posts(session) == [], "Instagram never asked"
    assert ms.recorded(db, "media-bridge-p1", "instagram_story")["state"] == ms.REFUSED
    assert len(alerts) == 1 and alerts[0].startswith(ms.FAILED_PREFIX)
    assert "not on Facebook's CDN" in alerts[0]
    assert ms.recorded(db, "media-bridge-p1", "facebook_story")["state"] == ms.LIVE


def test_the_largest_stored_copy_is_chosen():
    assert ms.facebook_cdn_image(IMAGES["images"]) == CDN
    assert ms.facebook_cdn_image(list(reversed(IMAGES["images"]))) == CDN


@pytest.mark.parametrize("images", [None, [], [{"source": CDN}], [{"height": 1, "width": 1}], "x"])
def test_no_stored_copy_is_refused_for_good(images):
    with pytest.raises(ms.StoryNotSentError) as caught:
        ms.facebook_cdn_image(images)
    assert caught.value.permanent


@pytest.mark.parametrize(
    "failure",
    [
        requests.exceptions.ConnectionError("connection reset"),
        Response({"error": {"code": 1, "message": "boom"}}, status=500),
    ],
)
@pytest.mark.parametrize("where", ["GET_900", "POST_222/media"])
def test_a_failed_copy_read_or_container_is_never_asked_again_in_the_same_pass(
    tmp_path, failure, where
):
    db, alerts = open_queue_db(tmp_path), []
    session = _session(**{where: [failure, *_session().answers[_key(where)]]})
    session.answers[("GET", f"{GRAPH}/222/stories")] = [EMPTY] * 4 + [{"data": [{"id": IG_STORY}]}]
    if where != "GET_900":  # the next pass reads the copy afresh
        session.answers[("GET", f"{GRAPH}/900")].append(IMAGES)
    _step(db, session, alerts, tmp_path)(_row(), _request())
    assert ms.recorded(db, "media-bridge-p1", "instagram_story") is None, "released"
    asked = [u for m, u, _ in session.sent if (m, u) == _key(where)]
    assert len(asked) == 1, "no blind retry in the same pass"
    assert len(alerts) == 1 and "failed once; asked again on the next story pass" in alerts[0]
    assert ms.recorded(db, "media-bridge-p1", "facebook_story")["state"] == ms.LIVE
    _pass(db, session, alerts)  # the next pass reads the surface first, then asks
    mark = ms.recorded(db, "media-bridge-p1", "instagram_story")
    assert (mark["state"], mark["post_id"]) == (ms.LIVE, IG_STORY)
    assert len(alerts) == 1
    _never_an_instagram_feed_post(session)


def _key(where):
    method, _, path = where.partition("_")
    return (method, f"{GRAPH}/{path}")


@pytest.mark.parametrize("made", [True, False])
def test_a_story_publish_with_no_answer_is_settled_by_its_container(tmp_path, made):
    """``media_publish``'s answer is lost: nothing is sent until ``VERIFY_WINDOW``
    has passed; then the container's own status decides. PUBLISHED (Meta made it)
    is recorded with no publish; FINISHED (provably not made) is published once,
    through the same container, and never again (owner, 2026-12-06)."""
    db, alerts = open_queue_db(tmp_path), []
    lost = requests.exceptions.ReadTimeout("read timed out")
    after = (
        [{"status_code": "PUBLISHED", "id": "c9"}, {"id": "c9", "permalink": "https://x/p/1"}]
        if made
        else [{"status_code": "FINISHED", "id": "c9"}]
    )
    session = _session(**{
        "POST_222/media_publish": [lost] + ([] if made else [{"id": "1802"}]),
        "GET_c9": [{"status_code": "FINISHED", "id": "c9"}, *after],
        "GET_222/content_publishing_limit": [
            {"data": [{"quota_usage": 3, "config": {"quota_total": 100}}]}
        ] * 2,
    })  # fmt: skip
    session.answers[("GET", f"{GRAPH}/222/stories")] = [EMPTY] * 8
    _step(db, session, alerts, tmp_path)(_row(), _request())
    assert ms.recorded(db, "media-bridge-p1", "instagram_story")["state"] == ms.UNCONFIRMED
    publishes = len(_ig_posts(session))
    _pass(db, session, alerts)  # too soon to judge: the surface is only read
    assert len(_ig_posts(session)) == publishes == 2, "not sent again before the read"
    later = lambda: _utc() + ms.VERIFY_WINDOW  # noqa: E731
    _pass(db, session, alerts, now=later)
    _pass(db, session, alerts, now=later)
    mark = ms.recorded(db, "media-bridge-p1", "instagram_story")
    containers = [u for u, _ in _ig_posts(session) if u.endswith("/222/media")]
    assert len(containers) == 1, "never a second container"
    if made:
        assert len(_ig_posts(session)) == 2, "Meta made it: nothing published again"
        assert (mark["state"], mark["post_id"]) == (ms.LIVE, "c9")
    else:
        assert len(_ig_posts(session)) == 3, "published again exactly once"
        assert (mark["state"], mark["post_id"]) == (ms.LIVE, "1802")
    assert len(alerts) == 1 and "answer was lost" in alerts[0]
    _never_an_instagram_feed_post(session)


def test_a_refused_facebook_read_never_pauses_instagram(tmp_path):
    db, alerts, paused = open_queue_db(tmp_path), [], []
    refused = Response({"error": {"code": 190, "message": "expired"}}, status=400)
    session = _session(GET_900=[refused])
    clients = {
        "facebook": clients_mod.FacebookStoryClient(CREDS, session=session),
        "instagram": clients_mod.InstagramStoryClient(CREDS, session=session),
    }
    copy = ms.Content(
        key="media-bridge-p1", kind="photo",
        feed={"instagram": ms.FeedPost("111_900", _utc() - timedelta(minutes=2))},
        image_sha256=SHA, story_from="facebook", source_photo_id="900",
    )  # fmt: skip
    ms.post_stories(
        db, [copy], surfaces=ms.parse_surfaces(None), clients=clients, alert=alerts.append,
        now=_utc, pause=lambda p, exc: paused.append(p),
    )  # fmt: skip
    assert paused == [] and _ig_posts(session) == []
    assert len(alerts) == 1 and "copy not read" in alerts[0]


def test_a_copy_with_no_facebook_photo_id_is_refused_once(tmp_path):
    db, alerts, session = open_queue_db(tmp_path), [], _session()
    row = {**_row(), "upload_kind": "something_else"}
    _step(db, session, alerts, tmp_path)(row, _request())
    assert ms.recorded(db, "media-bridge-p1", "instagram_story")["state"] == ms.REFUSED
    assert len(alerts) == 1 and "no Facebook photo to show" in alerts[0]
    assert _ig_posts(session) == []


def test_a_photo_sets_copy_shows_its_first_photo(tmp_path):
    db = open_queue_db(tmp_path)
    db.execute(
        "CREATE TABLE IF NOT EXISTS facebook_photo_set_children (delivery_id INTEGER, "
        "item_index INTEGER, photo_id TEXT)"
    )
    db.executemany(
        "INSERT INTO facebook_photo_set_children VALUES (7, ?, ?)", [(1, "902"), (0, "901")]
    )
    row = {"id": 7, "upload_kind": "facebook_page_photo_set", "platform_upload_id": "111_9"}
    assert ms._facebook_photo_id(db, row) == "901"


def test_the_copy_follows_a_facebook_post_only(tmp_path):
    with pytest.raises(ValueError):
        ms.photo_story_step(
            open_queue_db(tmp_path), "instagram", client=object(), alert=print,
            instagram_client=object(),
        )  # fmt: skip


def test_an_instagram_feed_posts_own_story_row_is_never_taken_over(tmp_path):
    db = open_queue_db(tmp_path)
    own = ms.Content(
        key="k", kind="photo", feed={"instagram": ms.FeedPost("1790", _utc())},
        image_url="https://gomoveshift.com/a.jpg",
    )  # fmt: skip
    ms.enroll_photo(db, own, "instagram", _utc())
    copy = ms.Content(
        key="k", kind="photo", feed={"instagram": ms.FeedPost("111_9", _utc())},
        image_sha256=SHA, story_from="facebook", source_photo_id="9",
    )  # fmt: skip
    ms.enroll_photo_copy(db, copy, "instagram", _utc())
    (found,) = ms.photo_contents(db, _utc())
    assert found.story_from is None and found.feed["instagram"].post_id == "1790"
