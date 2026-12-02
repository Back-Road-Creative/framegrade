"""Multi-photo Page post: client request shape and crash/replay contracts."""

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from gomoveshift.publishing.facebook_photo_client import (
    FacebookPagePhotoClient,
    FeedPostAuthBlockedError,
    FeedPostReadbackUnknownError,
    FeedPostReceipt,
    FeedPostStatus,
    FeedPostUnknownError,
    PhotoUploadAuthBlockedError,
    PhotoUploadReceipt,
    PhotoUploadUnknownError,
)
from gomoveshift.publishing.facebook_photo_set_delivery import (
    PHOTO_SET_KIND,
    STATUS_SET_STAGING,
    AuthorizedPhotoSet,
    FacebookPhotoSetDelivery,
    PhotoSetAuthBlockedError,
    PhotoSetAuthorizationError,
    PhotoSetPendingError,
    photo_set_attempt,
)
from gomoveshift.publishing.queue import enqueue, open_queue_db

TOKEN = "test-private-token-never-in-errors"  # noqa: S105 -- synthetic sentinel
NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
JPEGS = tuple(b"\xff\xd8\xff" + f"photo-{i}".encode() + b"\xff\xd9" for i in range(3))
SHAS = tuple(hashlib.sha256(j).hexdigest() for j in JPEGS)


class Response:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status
        self.headers = {"facebook-api-version": "v26.0"}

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
    return FacebookPagePhotoClient(
        {"page_id": "123", "page_access_token": TOKEN}, session=session
    ), session


# --- client ---------------------------------------------------------------


def test_feed_post_attaches_unpublished_photos_in_order():
    instance, session = client(Response({"id": "123_999"}))
    receipt = instance.create_feed_post("Day 12\n\n#Ireland", ["11", "22", "33"])
    assert receipt.post_id == "123_999" and receipt.photo_ids == ("11", "22", "33")
    method, url, options = session.calls[0]
    assert (method, url.rsplit("/", 2)[-2:]) == ("POST", ["123", "feed"])
    assert options["data"]["message"] == "Day 12\n\n#Ireland"
    assert [json.loads(options["data"][f"attached_media[{i}]"]) for i in range(3)] == [
        {"media_fbid": "11"},
        {"media_fbid": "22"},
        {"media_fbid": "33"},
    ]
    assert TOKEN not in json.dumps(options["data"])


@pytest.mark.parametrize("ids", [[], ["1"], ["1", "1"], ["1", "x"], [str(i) for i in range(11)]])
def test_feed_post_refuses_bad_photo_lists_before_network(ids):
    instance, session = client()
    with pytest.raises(ValueError):
        instance.create_feed_post("x", ids)
    assert session.calls == []


@pytest.mark.parametrize(
    "response, error",
    [
        (Response({"id": "999_1"}), FeedPostUnknownError),  # another Page's post
        (Response({"error": {}}, 500), FeedPostUnknownError),
        (OSError("lost"), FeedPostUnknownError),
        (Response({"error": {"code": 190}}, 400), FeedPostAuthBlockedError),
    ],
)
def test_feed_post_without_trustworthy_answer_stays_unknown(response, error):
    instance, _ = client(response)
    with pytest.raises(error) as caught:
        instance.create_feed_post("x", ["1", "2"])
    assert TOKEN not in str(caught.value)


def test_read_feed_post_checks_owner_and_flag():
    receipt = FeedPostReceipt("123_9", "123", ("1", "2"), "v21.0", None)
    instance, _ = client(Response({"id": "123_9", "is_published": True, "from": {"id": "123"}}))
    assert instance.read_feed_post(receipt) == FeedPostStatus("123_9", "123", True)
    instance, _ = client(Response({"id": "123_9", "is_published": True, "from": {"id": "77"}}))
    with pytest.raises(FeedPostReadbackUnknownError):
        instance.read_feed_post(receipt)


# --- delivery -------------------------------------------------------------


@pytest.fixture
def setup(tmp_path):
    db = open_queue_db(tmp_path)
    identifier = enqueue(db, "media-bridge-r1", 0, "facebook", "handoff-key")
    approval = AuthorizedPhotoSet(
        delivery_id=identifier,
        queue_plan_hash="handoff-key",
        plan_sha256="a" * 64,
        receipt_sha256="b" * 64,
        nonce="c" * 64,
        page_id="123",
        caption="Dooneen, Sheep's Head\n\nWalked out to the point.\n\n#Ireland",
        media_sha256s=SHAS,
        jpegs=JPEGS,
        valid_until=NOW + timedelta(minutes=5),
        kind="PHOTO_SET",
        timing="immediate",
        audience="public",
        media_purpose="publication_master",
    )
    authorize = Mock(return_value=approval)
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
        db, fb, authorize=authorize, worker_id="w", clock=lambda: NOW
    )
    yield db, identifier, approval, authorize, fb, delivery
    db.close()


def row(db, identifier):
    return dict(db.execute("SELECT * FROM deliveries WHERE id=?", (identifier,)).fetchone())


def test_one_post_with_every_photo_unpublished_first(setup):
    db, identifier, approval, authorize, fb, delivery = setup
    delivery.deliver(row(db, identifier))
    assert [c.kwargs["published"] for c in fb.upload_photo.call_args_list] == [False] * 3
    assert [c.kwargs["expected_sha256"] for c in fb.upload_photo.call_args_list] == list(SHAS)
    fb.create_feed_post.assert_called_once_with(approval.caption, ["100", "101", "102"])
    saved = row(db, identifier)
    assert saved["status"] == "published" and saved["upload_kind"] == PHOTO_SET_KIND
    assert saved["platform_post_id"] == "123_777" and saved["destination_account"] == "123"
    delivery.deliver(row(db, identifier))  # already done: no new writes
    assert fb.upload_photo.call_count == 3 and fb.create_feed_post.call_count == 1


def test_checkpoint_is_committed_before_each_write(setup, tmp_path):
    db, identifier, _, _, fb, delivery = setup
    import sqlite3

    seen = []

    def upload(data, **kw):
        other = sqlite3.connect(tmp_path / "social_queue.sqlite3")
        seen.append(other.execute("SELECT count(*) FROM facebook_photo_set_children").fetchone()[0])
        other.close()
        return PhotoUploadReceipt(str(len(seen)), "123", kw["expected_sha256"], False, "v", None)

    fb.upload_photo.side_effect = upload
    delivery.deliver(row(db, identifier))
    assert seen == [1, 2, 3]


def test_lost_photo_answer_holds_and_never_reuploads(setup):
    db, identifier, _, authorize, fb, delivery = setup
    calls = []

    def upload(data, **kw):
        calls.append(kw["expected_sha256"])
        if len(calls) == 2:
            raise PhotoUploadUnknownError("123")
        return PhotoUploadReceipt("1", "123", kw["expected_sha256"], False, "v", None)

    fb.upload_photo.side_effect = upload
    with pytest.raises(PhotoSetPendingError):
        delivery.deliver(row(db, identifier))
    with pytest.raises(PhotoSetPendingError):
        delivery.deliver(row(db, identifier))
    assert len(calls) == 2 and fb.create_feed_post.call_count == 0
    assert row(db, identifier)["status"] == STATUS_SET_STAGING


def test_refused_token_pauses_facebook(setup):
    db, identifier, _, _, fb, delivery = setup
    fb.upload_photo.side_effect = PhotoUploadAuthBlockedError("123")
    with pytest.raises(PhotoSetAuthBlockedError):
        delivery.deliver(row(db, identifier))


def test_lost_post_answer_is_never_posted_again(setup):
    db, identifier, _, _, fb, delivery = setup
    fb.create_feed_post.side_effect = FeedPostUnknownError("123")
    with pytest.raises(PhotoSetPendingError):
        delivery.deliver(row(db, identifier))
    fb.create_feed_post.side_effect = None
    with pytest.raises(PhotoSetPendingError):
        delivery.deliver(row(db, identifier))
    assert fb.create_feed_post.call_count == 1
    assert photo_set_attempt(db, identifier)["post_started_at"]


def test_resume_after_expiry_needs_matching_fresh_authority(setup):
    db, identifier, approval, authorize, fb, delivery = setup
    clock = {"now": NOW}
    delivery._clock = lambda: clock["now"]
    ids = iter(range(500, 600))

    def upload(data, **kw):
        if kw["expected_sha256"] == SHAS[-1]:
            clock["now"] = NOW + timedelta(minutes=10)  # approval runs out mid-set
        return PhotoUploadReceipt(str(next(ids)), "123", kw["expected_sha256"], False, "v", None)

    fb.upload_photo.side_effect = upload
    with pytest.raises(PhotoSetPendingError):
        delivery.deliver(row(db, identifier))
    assert fb.create_feed_post.call_count == 0
    fresh = clock["now"] + timedelta(minutes=5)
    # A fresh authority for different words cannot finish this set.
    authorize.return_value = replace(approval, caption="changed", valid_until=fresh)
    with pytest.raises(PhotoSetAuthorizationError):
        delivery.deliver(row(db, identifier))
    authorize.return_value = replace(approval, valid_until=fresh)
    delivery.deliver(row(db, identifier))
    assert fb.upload_photo.call_count == 3 and fb.create_feed_post.call_count == 1
    fb.create_feed_post.assert_called_with(approval.caption, ["500", "501", "502"])
    assert row(db, identifier)["status"] == "published"


def test_unconfirmed_read_keeps_reading_only(setup):
    db, identifier, _, _, fb, delivery = setup
    fb.read_feed_post.side_effect = FeedPostReadbackUnknownError("123", "123_777")
    with pytest.raises(PhotoSetPendingError):
        delivery.deliver(row(db, identifier))
    fb.read_feed_post.side_effect = None
    delivery.deliver(row(db, identifier))
    assert row(db, identifier)["status"] == "published"
    assert fb.create_feed_post.call_count == 1


@pytest.mark.parametrize(
    "change",
    [
        {"media_sha256s": SHAS[:1], "jpegs": JPEGS[:1]},  # one photo is not a gallery
        {"media_sha256s": SHAS[::-1]},  # bytes don't match their hashes
        {"kind": "PHOTO"},
        {"page_id": "999"},
        {"valid_until": NOW + timedelta(hours=1)},
    ],
)
def test_bad_authority_writes_nothing(setup, change):
    db, identifier, approval, authorize, fb, delivery = setup
    authorize.return_value = replace(approval, **change)
    with pytest.raises(PhotoSetAuthorizationError):
        delivery.deliver(row(db, identifier))
    assert fb.upload_photo.call_count == 0 and photo_set_attempt(db, identifier) is None


# --- alt text ----------------------------------------------------------------


@pytest.mark.parametrize(
    "alt_texts, sent",
    [
        (("Pier", "", "x" * 250), ["Pier", None, "x" * 200]),  # present, empty, over 200
        (("", "", ""), [None, None, None]),  # all empty: none sent
        (["Pier", "Gate"], [None, None, None]),  # not one per photo: none sent
    ],
)
def test_each_unpublished_upload_carries_its_alt_text(setup, alt_texts, sent):
    db, identifier, approval, authorize, fb, delivery = setup
    authorize.return_value = replace(approval, alt_texts=alt_texts)
    delivery.deliver(row(db, identifier))
    calls = fb.upload_photo.call_args_list
    assert [c.kwargs.get("alt_text") for c in calls] == sent
    assert all(("alt_text" in c.kwargs) is (s is not None) for c, s in zip(calls, sent))
    assert photo_set_attempt(db, identifier)["request"]["alt_texts"] == list(alt_texts)


def test_a_set_without_alt_texts_keeps_the_old_calls(setup):
    db, identifier, approval, _, fb, delivery = setup
    assert approval.alt_texts is None
    delivery.deliver(row(db, identifier))
    assert all("alt_text" not in c.kwargs for c in fb.upload_photo.call_args_list)
    assert "alt_texts" not in photo_set_attempt(db, identifier)["request"]
