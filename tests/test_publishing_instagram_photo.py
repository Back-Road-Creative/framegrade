"""Instagram photo and carousel post: client request shape and crash/replay contracts."""

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from gomoveshift.publishing.instagram_photo_client import (
    InstagramContainerAuthBlockedError,
    InstagramContainerError,
    InstagramMedia,
    InstagramPhotoClient,
    InstagramPublishAuthBlockedError,
    InstagramPublishUnknownError,
    InstagramReadUnknownError,
)
from gomoveshift.publishing.instagram_photo_delivery import (
    IG_CAROUSEL_KIND,
    IG_PHOTO_KIND,
    STATUS_IG_RECONCILE,
    STATUS_IG_STAGING,
    AuthorizedInstagramPhotos,
    InstagramAuthBlockedError,
    InstagramAuthorizationError,
    InstagramPendingError,
    InstagramPhotoDelivery,
    instagram_photo_attempt,
)
from gomoveshift.publishing.queue import enqueue, open_queue_db

TOKEN = "test-private-token-never-in-errors"  # noqa: S105 -- synthetic sentinel
NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
JPEGS = tuple(b"\xff\xd8\xff" + f"photo-{i}".encode() + b"\xff\xd9" for i in range(3))
SHAS = tuple(hashlib.sha256(j).hexdigest() for j in JPEGS)
URLS = tuple(f"https://gomoveshift.com/media/{s}.jpg" for s in SHAS)
CAPTION = "Dooneen, Sheep's Head\n\nFull story at the link in our bio.\n\n#Ireland"


class Response:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        return self.body


class Session:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def mount(self, *_):
        pass

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def client(*responses):
    session = Session(*responses)
    return InstagramPhotoClient(
        {"ig_user_id": "1784", "page_access_token": TOKEN}, session=session
    ), session


# --- client ---------------------------------------------------------------


def test_carousel_request_shape_and_token_only_in_header():
    instance, session = client(
        Response({"id": "11"}), Response({"id": "22"}), Response({"id": "33"})
    )
    children = [instance.create_carousel_item(URLS[0]), instance.create_carousel_item(URLS[1])]
    assert instance.create_carousel(children, CAPTION) == "33"
    first, _, parent = session.calls
    assert first[1].endswith("/1784/media")
    assert first[2]["data"] == {"image_url": URLS[0], "is_carousel_item": "true"}
    assert parent[2]["data"] == {"media_type": "CAROUSEL", "children": "11,22", "caption": CAPTION}
    assert all(TOKEN not in json.dumps(c[2]["data"]) for c in session.calls)
    assert all(c[2]["headers"]["Authorization"] == f"Bearer {TOKEN}" for c in session.calls)
    assert all(c[2]["allow_redirects"] is False for c in session.calls)


@pytest.mark.parametrize(
    "children", [[], ["1"], ["1", "1"], ["1", "x"], [str(i) for i in range(11)]]
)
def test_carousel_refuses_bad_child_lists_before_network(children):
    instance, session = client()
    with pytest.raises(ValueError):
        instance.create_carousel(children, "x")
    assert session.calls == []


def test_photo_container_refuses_long_caption_and_plain_http():
    instance, session = client()
    with pytest.raises(ValueError):
        instance.create_photo_container(URLS[0], "x" * 2201)
    with pytest.raises(ValueError):
        instance.create_photo_container("http://gomoveshift.com/a.jpg", "x")
    assert session.calls == []


@pytest.mark.parametrize(
    "response, error",
    [
        (Response({"id": "abc"}), InstagramContainerError),
        (Response({"error": {}}, 500), InstagramContainerError),
        (OSError("lost"), InstagramContainerError),
        (Response({"error": {"code": 190}}, 400), InstagramContainerAuthBlockedError),
    ],
)
def test_container_failure_is_retryable_not_unknown(response, error):
    instance, _ = client(response)
    with pytest.raises(error) as caught:
        instance.create_photo_container(URLS[0], "x")
    assert caught.value.queue_state in ("retry", "auth_blocked")
    assert TOKEN not in str(caught.value)


@pytest.mark.parametrize(
    "response, error",
    [
        (Response({"id": "x"}), InstagramPublishUnknownError),
        (Response({"error": {}}, 500), InstagramPublishUnknownError),
        (OSError("lost"), InstagramPublishUnknownError),
        (Response({}, 401), InstagramPublishAuthBlockedError),
    ],
)
def test_publish_without_trustworthy_answer_stays_unknown(response, error):
    instance, _ = client(response)
    with pytest.raises(error) as caught:
        instance.publish("33")
    assert TOKEN not in str(caught.value)


@pytest.mark.parametrize(
    "body, left",
    [
        ({"data": [{"quota_usage": 3, "config": {"quota_total": 50}}]}, True),
        ({"data": [{"quota_usage": 50, "config": {"quota_total": 50}}]}, False),
        ({"data": []}, False),
        ({"data": [{"quota_usage": "3", "config": {"quota_total": 50}}]}, False),
    ],
)
def test_quota_unknown_counts_as_none_left(body, left):
    instance, _ = client(Response(body))
    assert instance.quota_left() is left


def test_read_media_checks_owner_and_permalink():
    good = {
        "id": "90",
        "owner": {"id": "1784"},
        "permalink": "https://www.instagram.com/p/abc/",
        "caption": CAPTION,
        "timestamp": "2026-11-30T12:00:00+0000",
    }
    instance, _ = client(Response(good))
    assert instance.read_media("90").permalink == "https://www.instagram.com/p/abc/"
    for change in ({"owner": {"id": "77"}}, {"permalink": "https://evil.example/p"}, {"id": "91"}):
        instance, _ = client(Response({**good, **change}))
        with pytest.raises(InstagramReadUnknownError):
            instance.read_media("90")


# --- delivery -------------------------------------------------------------


def media(media_id="900", caption=CAPTION, timestamp="2026-11-30T12:00:30+0000"):
    return InstagramMedia(
        media_id, "1784", f"https://www.instagram.com/p/{media_id}/", caption, timestamp
    )


def approval_for(identifier, count):
    return AuthorizedInstagramPhotos(
        delivery_id=identifier,
        queue_plan_hash="handoff-key",
        plan_sha256="a" * 64,
        receipt_sha256="b" * 64,
        nonce="c" * 64,
        ig_user_id="1784",
        caption=CAPTION,
        media_sha256s=SHAS[:count],
        image_urls=URLS[:count],
        valid_until=NOW + timedelta(minutes=5),
        kind="PHOTO" if count == 1 else "PHOTO_SET",
        timing="immediate",
        audience="public",
        media_purpose="publication_master",
    )


@pytest.fixture(params=[3])
def setup(tmp_path, request):
    db = open_queue_db(tmp_path)
    identifier = enqueue(db, "media-bridge-r1", 0, "instagram", "handoff-key")
    approval = approval_for(identifier, request.param)
    authorize = Mock(return_value=approval)
    ig = Mock(account_id="1784")
    counter = iter(range(100, 200))
    ig.create_photo_container.side_effect = lambda url, caption: str(next(counter))
    ig.create_carousel_item.side_effect = lambda url: str(next(counter))
    ig.create_carousel.side_effect = lambda children, caption: str(next(counter))
    ig.container_status.return_value = "FINISHED"
    ig.quota_left.return_value = True
    ig.publish.return_value = "900"
    ig.read_media.return_value = media()
    ig.recent_media.return_value = []
    served = dict(zip(URLS, JPEGS))
    fetch = Mock(side_effect=lambda url: served[url])
    delivery = InstagramPhotoDelivery(
        db,
        ig,
        authorize=authorize,
        fetch=fetch,
        worker_id="w",
        clock=lambda: NOW,
        sleep=lambda _: None,
    )
    yield db, identifier, approval, authorize, ig, fetch, delivery
    db.close()


def row(db, identifier):
    return dict(db.execute("SELECT * FROM deliveries WHERE id=?", (identifier,)).fetchone())


def test_carousel_posts_once_with_every_photo_in_order(setup):
    db, identifier, approval, _, ig, fetch, delivery = setup
    delivery.deliver(row(db, identifier))
    assert [c.args[0] for c in fetch.call_args_list] == list(URLS)
    assert [c.args[0] for c in ig.create_carousel_item.call_args_list] == list(URLS)
    ig.create_carousel.assert_called_once_with(["100", "101", "102"], CAPTION)
    ig.publish.assert_called_once_with("103")
    saved = row(db, identifier)
    assert saved["status"] == "published" and saved["upload_kind"] == IG_CAROUSEL_KIND
    assert saved["platform_post_id"] == "https://www.instagram.com/p/900/"
    assert saved["destination_account"] == "1784"
    delivery.deliver(row(db, identifier))  # already done: no new writes
    assert ig.publish.call_count == 1


@pytest.mark.parametrize("setup", [1], indirect=True)
def test_one_photo_is_a_single_photo_post(setup):
    db, identifier, _, _, ig, _, delivery = setup
    delivery.deliver(row(db, identifier))
    ig.create_photo_container.assert_called_once_with(URLS[0], CAPTION)
    assert ig.create_carousel.call_count == 0
    assert row(db, identifier)["upload_kind"] == IG_PHOTO_KIND


@pytest.mark.parametrize(
    "served",
    [
        JPEGS[1],  # another approved photo at the wrong URL
        b"\xff\xd8\xffre-encoded\xff\xd9",  # re-encoded bytes
        OSError("down"),
    ],
)
def test_url_that_does_not_serve_the_approved_photo_holds_before_any_container(setup, served):
    db, identifier, _, _, ig, fetch, delivery = setup
    if isinstance(served, Exception):
        fetch.side_effect = served
    else:
        fetch.side_effect = lambda url: served
    with pytest.raises(InstagramPendingError):
        delivery.deliver(row(db, identifier))
    assert ig.create_carousel_item.call_count == 0 and ig.publish.call_count == 0
    assert instagram_photo_attempt(db, identifier)["publish_started_at"] is None


def test_container_trouble_is_retried_with_new_containers(setup):
    db, identifier, _, _, ig, _, delivery = setup
    ig.container_status.side_effect = ["FINISHED", "ERROR"]
    with pytest.raises(InstagramPendingError):
        delivery.deliver(row(db, identifier))
    assert ig.publish.call_count == 0 and row(db, identifier)["status"] == STATUS_IG_STAGING
    ig.container_status.side_effect = None
    delivery.deliver(row(db, identifier))
    assert ig.publish.call_count == 1 and row(db, identifier)["status"] == "published"


def test_container_that_never_finishes_holds(setup):
    db, identifier, _, _, ig, _, delivery = setup
    ig.container_status.return_value = "IN_PROGRESS"
    with pytest.raises(InstagramPendingError):
        delivery.deliver(row(db, identifier))
    assert ig.publish.call_count == 0


def test_no_quota_left_holds_without_publishing(setup):
    db, identifier, _, _, ig, _, delivery = setup
    ig.quota_left.return_value = False
    with pytest.raises(InstagramPendingError):
        delivery.deliver(row(db, identifier))
    assert ig.publish.call_count == 0


def test_refused_token_pauses_instagram(setup):
    db, identifier, _, _, ig, _, delivery = setup
    ig.create_carousel_item.side_effect = InstagramContainerAuthBlockedError("1784")
    with pytest.raises(InstagramAuthBlockedError):
        delivery.deliver(row(db, identifier))


def test_checkpoint_is_committed_before_publish(setup, tmp_path):
    db, identifier, _, _, ig, _, delivery = setup
    import sqlite3

    seen = []

    def publish(container):
        other = sqlite3.connect(tmp_path / "social_queue.sqlite3")
        seen.append(
            other.execute(
                "SELECT container_id, publish_started_at FROM instagram_photo_attempts"
            ).fetchone()
        )
        other.close()
        return "900"

    ig.publish.side_effect = publish
    delivery.deliver(row(db, identifier))
    assert seen[0][0] == "103" and seen[0][1]


def test_lost_publish_answer_is_never_published_again(setup):
    db, identifier, _, _, ig, _, delivery = setup
    ig.publish.side_effect = InstagramPublishUnknownError("1784")
    with pytest.raises(InstagramPendingError):
        delivery.deliver(row(db, identifier))
    with pytest.raises(InstagramPendingError):  # nothing found yet: hold
        delivery.deliver(row(db, identifier))
    assert ig.publish.call_count == 1
    ig.recent_media.return_value = [
        media("800", caption="another day"),
        media("900"),
    ]
    delivery.deliver(row(db, identifier))
    saved = row(db, identifier)
    assert saved["status"] == "published" and saved["platform_upload_id"] == "900"
    assert ig.publish.call_count == 1


def test_lost_publish_with_two_matches_or_an_older_match_holds(setup):
    db, identifier, _, _, ig, _, delivery = setup
    ig.publish.side_effect = InstagramPublishUnknownError("1784")
    with pytest.raises(InstagramPendingError):
        delivery.deliver(row(db, identifier))
    ig.recent_media.return_value = [media("900"), media("901")]
    with pytest.raises(InstagramPendingError):
        delivery.deliver(row(db, identifier))
    ig.recent_media.return_value = [media("700", timestamp="2026-11-29T12:00:00+0000")]
    with pytest.raises(InstagramPendingError):
        delivery.deliver(row(db, identifier))
    assert row(db, identifier)["platform_upload_id"] is None and ig.publish.call_count == 1


def test_refused_publish_pauses_and_never_repeats(setup):
    db, identifier, _, _, ig, _, delivery = setup
    ig.publish.side_effect = InstagramPublishAuthBlockedError("1784")
    with pytest.raises(InstagramAuthBlockedError):
        delivery.deliver(row(db, identifier))
    ig.publish.side_effect = None
    with pytest.raises(InstagramPendingError):
        delivery.deliver(row(db, identifier))
    assert ig.publish.call_count == 1


def test_unconfirmed_read_keeps_reading_only(setup):
    db, identifier, _, _, ig, _, delivery = setup
    ig.read_media.side_effect = InstagramReadUnknownError("1784")
    with pytest.raises(InstagramPendingError):
        delivery.deliver(row(db, identifier))
    assert row(db, identifier)["status"] == STATUS_IG_RECONCILE
    ig.read_media.side_effect = None
    delivery.deliver(row(db, identifier))
    assert row(db, identifier)["status"] == "published" and ig.publish.call_count == 1


def test_read_with_other_caption_does_not_confirm(setup):
    db, identifier, _, _, ig, _, delivery = setup
    ig.read_media.return_value = media(caption="something else")
    with pytest.raises(InstagramPendingError):
        delivery.deliver(row(db, identifier))
    assert row(db, identifier)["status"] == STATUS_IG_RECONCILE


def test_resume_needs_matching_fresh_authority(setup):
    db, identifier, approval, authorize, ig, _, delivery = setup
    ig.quota_left.return_value = False
    with pytest.raises(InstagramPendingError):
        delivery.deliver(row(db, identifier))
    ig.quota_left.return_value = True
    authorize.return_value = replace(approval, caption="changed")
    with pytest.raises(InstagramAuthorizationError):
        delivery.deliver(row(db, identifier))
    authorize.return_value = replace(approval, image_urls=URLS[::-1])
    with pytest.raises(InstagramAuthorizationError):
        delivery.deliver(row(db, identifier))
    authorize.return_value = approval
    delivery.deliver(row(db, identifier))
    assert ig.publish.call_count == 1 and row(db, identifier)["status"] == "published"


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "PHOTO"},  # three photos are a carousel
        {"ig_user_id": "999"},
        {"valid_until": NOW + timedelta(hours=1)},
        {"valid_until": NOW - timedelta(seconds=1)},
        {"image_urls": URLS[:2]},
        {"image_urls": ("http://gomoveshift.com/a.jpg",) + URLS[1:]},
        {"media_sha256s": (SHAS[0], SHAS[0], SHAS[1])},
        {"caption": "x" * 2201},
        {"audience": "friends"},
    ],
)
def test_bad_authority_writes_nothing(setup, change):
    db, identifier, approval, authorize, ig, fetch, delivery = setup
    authorize.return_value = replace(approval, **change)
    with pytest.raises(InstagramAuthorizationError):
        delivery.deliver(row(db, identifier))
    assert fetch.call_count == 0 and ig.publish.call_count == 0
    assert instagram_photo_attempt(db, identifier) is None


def test_facebook_row_is_refused(tmp_path):
    db = open_queue_db(tmp_path)
    identifier = enqueue(db, "media-bridge-r1", 0, "facebook", "handoff-key")
    delivery = InstagramPhotoDelivery(db, Mock(account_id="1784"), clock=lambda: NOW)
    with pytest.raises(InstagramAuthorizationError):
        delivery.deliver(row(db, identifier))
    db.close()


# --- alt text ----------------------------------------------------------------


def test_containers_send_alt_text_only_when_there_is_some():
    instance, session = client(
        Response({"id": "11"}), Response({"id": "22"}), Response({"id": "33"})
    )
    instance.create_carousel_item(URLS[0], alt_text="A stone pier")
    instance.create_carousel_item(URLS[1], alt_text="   ")
    instance.create_photo_container(URLS[0], CAPTION, alt_text="y" * 250)
    first, second, single = (c[2]["data"] for c in session.calls)
    assert first == {"image_url": URLS[0], "is_carousel_item": "true", "alt_text": "A stone pier"}
    assert second == {"image_url": URLS[1], "is_carousel_item": "true"}  # empty: left out
    assert single["alt_text"] == "y" * 200  # the site's 200-character limit


def _alt_fakes(ig):
    counter = iter(range(300, 400))
    ig.create_photo_container.side_effect = lambda url, caption, **kw: str(next(counter))
    ig.create_carousel_item.side_effect = lambda url, **kw: str(next(counter))


@pytest.mark.parametrize(
    "alt_texts, sent",
    [
        (("Pier", "", "x" * 250), ["Pier", None, "x" * 200]),  # present, empty, over 200
        (["", "", ""], [None, None, None]),
        (("Pier",), [None, None, None]),  # not one per photo: none sent
    ],
)
def test_carousel_children_carry_their_alt_text(setup, alt_texts, sent):
    db, identifier, approval, authorize, ig, _, delivery = setup
    _alt_fakes(ig)
    authorize.return_value = replace(approval, alt_texts=alt_texts)
    delivery.deliver(row(db, identifier))
    calls = ig.create_carousel_item.call_args_list
    assert [c.kwargs.get("alt_text") for c in calls] == sent
    assert all(("alt_text" in c.kwargs) is (s is not None) for c, s in zip(calls, sent))
    assert instagram_photo_attempt(db, identifier)["request"]["alt_texts"] == list(alt_texts)


@pytest.mark.parametrize("setup", [1], indirect=True)
def test_single_photo_container_carries_its_alt_text(setup):
    db, identifier, approval, authorize, ig, _, delivery = setup
    _alt_fakes(ig)
    authorize.return_value = replace(approval, alt_texts=("A stone pier",))
    delivery.deliver(row(db, identifier))
    ig.create_photo_container.assert_called_once_with(URLS[0], CAPTION, alt_text="A stone pier")


def test_photos_without_alt_texts_keep_the_old_calls(setup):
    db, identifier, approval, _, ig, _, delivery = setup
    assert approval.alt_texts is None  # the old call shape (the fixture's fakes take no alt)
    delivery.deliver(row(db, identifier))
    assert all(c.kwargs == {} for c in ig.create_carousel_item.call_args_list)
    assert "alt_texts" not in instagram_photo_attempt(db, identifier)["request"]
