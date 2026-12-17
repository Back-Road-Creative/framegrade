"""The media bridge's reel on Instagram: posted once, read back, never resent.

Owner, 2026-12-05: every reel goes to Facebook, Instagram and YouTube Shorts, and
reaches the stories too, enforced in code. ``InstagramReelDelivery`` posts the
bridge's approved reel as an Instagram reel through the existing Graph client,
with the bridge's authority, a ledger (proof and receipt) and its story step.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from gomoveshift.publishing import instagram_reel_delivery as mod
from gomoveshift.publishing.instagram_adapter import (
    ContainerHandle,
    InstagramAuthBlockedError,
    InstagramPublishingLimitError,
    InstagramReelsAdapter,
    InstagramUploadError,
)
from gomoveshift.publishing.instagram_reel_delivery import (
    AuthorizedInstagramReel,
    InstagramReelAuthBlockedError,
    InstagramReelAuthorizationError,
    InstagramReelDelivery,
    InstagramReelNotPostedError,
    InstagramReelPendingError,
    instagram_reel_attempt,
)
from gomoveshift.publishing.instagram_reels_spec import ReelsSpecError
from gomoveshift.publishing.meta_surfaces import StoryResult
from gomoveshift.publishing.queue import enqueue, open_queue_db
from tests.test_day_reel_four_surfaces_e2e import CREDS, GRAPH, StrictSession

VIDEO = b"exact-approved-reel-bytes"
SHA = hashlib.sha256(VIDEO).hexdigest()
CAPTION = "Walked out the Sheep's Head to the lighthouse at dusk"
START = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
UPLOAD = "https://rupload.facebook.com/ig-api-upload/v21.0/17900"


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now


class Client:
    """A scripted Instagram reels client: records every call."""

    account_id = "222"

    def __init__(self, *, recent=(), upload_fail=0, statuses=None, publish=None):
        self.calls, self.recent = [], list(recent)
        self.upload_fail, self.statuses = upload_fail, list(statuses or [])
        self.publish, self.containers = publish, 0

    def list_recent_media(self, limit=50, **_):
        self.calls.append(("recent", limit))
        return list(self.recent)

    def create_container(self, payload):
        self.containers += 1
        identifier = str(17900 + self.containers)
        self.calls.append(("create", payload.caption))
        return ContainerHandle(identifier, UPLOAD, START)

    def upload_video(self, url, data):
        self.calls.append(("upload", hashlib.sha256(data).hexdigest()))
        if self.upload_fail:
            self.upload_fail -= 1
            raise InstagramUploadError("[rupload http=500 type=x retriable=-] failed")

    def check_container_status(self, container_id):
        self.calls.append(("status", container_id))
        return {"status_code": self.statuses.pop(0) if self.statuses else "FINISHED"}

    def check_publishing_limit(self):
        self.calls.append(("limit",))
        if isinstance(self.publish, InstagramPublishingLimitError):
            raise self.publish

    def publish_media(self, container_id):
        self.calls.append(("publish", container_id))
        if isinstance(self.publish, BaseException):
            raise self.publish
        self.recent.insert(0, live(CAPTION))
        return "18000"

    def made(self, kind):
        return [c for c in self.calls if c[0] == kind]


def live(caption, media_id="18000", when=START, kind="REELS"):
    return dict(
        id=media_id,
        caption=caption,
        permalink=f"https://www.instagram.com/reel/{media_id}/",
        timestamp=when.strftime("%Y-%m-%dT%H:%M:%S+0000"),
        media_product_type=kind,
    )


def _proof(identifier, clock, *, caption=CAPTION, account="222"):
    return AuthorizedInstagramReel(
        delivery_id=identifier, queue_plan_hash="ig-handoff", plan_sha256="a" * 64,
        receipt_sha256="b" * 64, nonce="c" * 64, item_index=0, ig_user_id=account,
        caption=caption, media_sha256=SHA, video_bytes=VIDEO,
        not_before=clock() - timedelta(seconds=1), not_after=clock() + timedelta(hours=1),
        valid_until=clock() + timedelta(minutes=10), kind="VIDEO", audience="public",
        media_purpose="publication_master",
    )  # fmt: skip


@pytest.fixture
def setup(tmp_path):
    clock = Clock()
    db = open_queue_db(tmp_path)
    identifier = enqueue(db, "media-bridge-r1", 0, "instagram", "ig-handoff")
    story = Mock(name="story", return_value=StoryResult())

    def make(client, *, authorize=None, prepare=None):
        authorize = authorize or Mock(side_effect=lambda i: _proof(i, clock))
        return InstagramReelDelivery(
            db, client, authorize=authorize, clock=clock, story=story,
            prepare_video=prepare or (lambda data: data), sleep=lambda _: None,
            monotonic=lambda: 0.0,
        )  # fmt: skip

    return db, identifier, clock, story, make


def _ledger(db, identifier):
    return instagram_reel_attempt(db, identifier)


def _queue_row(db, identifier):
    return dict(db.execute("SELECT * FROM deliveries WHERE id=?", (identifier,)).fetchone())


def test_posts_the_approved_reel_once_with_receipt_proof_and_story(setup):
    db, identifier, clock, story, make = setup
    client = Client()
    receipt = make(client).deliver(identifier)
    assert [c[0] for c in client.calls] == [
        "recent", "create", "upload", "status", "limit", "publish", "recent",
    ]  # fmt: skip
    assert client.made("upload") == [("upload", SHA)], "the approved bytes"
    assert receipt.media_id == "18000" and receipt.evidence == "publish_confirmed"
    assert receipt.permalink == "https://www.instagram.com/reel/18000/"
    assert (receipt.plan_sha256, receipt.media_sha256) == ("a" * 64, SHA)
    row = _ledger(db, identifier)
    assert row["state"] == "published" and row["container_id"] == "17901"
    binding = json.loads(row["binding"])
    assert hashlib.sha256(row["binding"].encode()).hexdigest() == row["binding_sha256"]
    assert binding["caption"] == CAPTION and binding["ig_user_id"] == "222"
    # The ledger is the record, as for the bridge's Facebook reel: the queue row
    # is only the delivery's identity, so no other sweep reads it as a post.
    assert _queue_row(db, identifier)["status"] == "queued"
    # The reel's Instagram story step runs once, keyed on the queue row.
    story.assert_called_once()
    posted_row, request, post_id = story.call_args.args
    assert (posted_row["project_name"], posted_row["short_index"]) == ("media-bridge-r1", 0)
    assert request == dict(caption=CAPTION, media_sha256=SHA) and post_id == "18000"
    # Asked again: the receipt, and nothing sent or read.
    count = len(client.calls)
    assert make(client).deliver(identifier) == receipt
    assert len(client.calls) == count and story.call_count == 1


@pytest.mark.parametrize(
    "failure",
    [RuntimeError("story client broke"), InstagramAuthBlockedError("token refused")],
    ids=["story-failed", "token-refused"],
)
def test_a_failing_story_step_leaves_the_reel_published(setup, failure, caplog):
    """The story step's failure never reaches the reel: story_after_publish logs
    it (a refused token apart, for the story pass to pause Instagram) and the
    reel's receipt stands; the story pass asks the recorded reel again."""
    db, identifier, _, story, make = setup
    story.side_effect = failure
    client = Client()
    receipt = make(client).deliver(identifier)
    assert receipt.media_id == "18000" and _ledger(db, identifier)["state"] == "published"
    story.assert_called_once()
    refused = "access token refused" in caplog.text
    assert refused == isinstance(failure, InstagramAuthBlockedError)
    assert make(client).deliver(identifier) == receipt and story.call_count == 1


def test_a_caption_already_on_instagram_is_never_posted_again(setup):
    db, identifier, _, story, make = setup
    client = Client(recent=[live(CAPTION, "17000", START - timedelta(days=1))])
    with pytest.raises(InstagramReelNotPostedError) as caught:
        make(client).deliver(identifier)
    assert caught.value.state == mod.ALREADY_LIVE and "17000" in caught.value.reason
    assert [c[0] for c in client.calls] == ["recent"]
    assert _ledger(db, identifier)["state"] == mod.ALREADY_LIVE
    with pytest.raises(InstagramReelNotPostedError):
        make(client).deliver(identifier)
    assert len(client.calls) == 1 and not story.called


def test_a_failed_upload_starts_over_on_a_fresh_private_container(setup):
    db, identifier, _, _, make = setup
    client = Client(upload_fail=2)
    make(client).deliver(identifier)
    assert len(client.made("create")) == 3 and len(client.made("publish")) == 1
    assert client.made("publish") == [("publish", "17903")]
    assert _ledger(db, identifier)["container_id"] == "17903"


def test_a_refused_container_starts_over_and_nothing_is_published_from_it(setup):
    db, identifier, _, _, make = setup
    client = Client(statuses=["IN_PROGRESS", "ERROR", "FINISHED"])
    make(client).deliver(identifier)
    assert client.made("publish") == [("publish", "17902")]


def test_every_upload_failing_holds_with_nothing_published_then_resumes(setup):
    db, identifier, _, _, make = setup
    client = Client(upload_fail=3)
    with pytest.raises(InstagramReelPendingError, match="nothing published"):
        make(client).deliver(identifier)
    assert not client.made("publish")
    assert _ledger(db, identifier)["state"] == "container"
    # No publish was ever sent: a fresh authorization carries on, on a fresh
    # container, and the duplicate check is not asked again.
    recent = len(client.made("recent"))
    make(client).deliver(identifier)
    assert len(client.made("publish")) == 1
    assert len(client.made("recent")) == recent + 1, "only the confirming read"


def test_a_publish_with_no_answer_is_found_never_resent(setup):
    db, identifier, clock, story, make = setup
    client = Client(publish=TimeoutError("read timed out"))
    client.recent = []

    def lost(container_id):  # the publish went through, its answer was lost
        client.calls.append(("publish", container_id))
        client.recent.insert(0, live(CAPTION, "18001", clock() + timedelta(seconds=5)))
        raise TimeoutError("read timed out")

    client.publish_media = lost
    receipt = make(client).deliver(identifier)
    assert receipt.media_id == "18001" and receipt.evidence == "found_after_unknown"
    assert len(client.made("publish")) == 1 and story.call_count == 1


def test_an_unconfirmed_publish_is_only_read_then_settled_with_one_reason(setup):
    db, identifier, clock, story, make = setup
    client = Client(publish=TimeoutError("read timed out"))
    with pytest.raises(InstagramReelPendingError, match="unconfirmed"):
        make(client).deliver(identifier)
    authorize = Mock(side_effect=AssertionError("a read needs no new authority"))
    with pytest.raises(InstagramReelPendingError):
        make(client, authorize=authorize).deliver(identifier)
    clock.now += mod.RECONCILE_WINDOW + timedelta(minutes=1)
    with pytest.raises(InstagramReelNotPostedError) as caught:
        make(client, authorize=authorize).deliver(identifier)
    assert caught.value.state == mod.UNCONFIRMED
    with pytest.raises(InstagramReelNotPostedError):
        make(client, authorize=authorize).deliver(identifier)
    assert len(client.made("publish")) == 1 and not story.called


def test_an_older_post_with_the_same_caption_is_not_taken_for_a_lost_publish(setup):
    db, identifier, clock, _, make = setup
    client = Client(publish=TimeoutError("read timed out"))
    client.recent = []

    def lost(container_id):
        client.calls.append(("publish", container_id))
        client.recent.append(live(CAPTION, "16000", clock() - timedelta(hours=1)))
        raise TimeoutError("read timed out")

    client.publish_media = lost
    with pytest.raises(InstagramReelPendingError):
        make(client).deliver(identifier)
    assert _ledger(db, identifier)["state"] == "publish_unknown"


def test_the_publishing_limit_sends_nothing_and_holds(setup):
    db, identifier, _, _, make = setup
    client = Client(publish=InstagramPublishingLimitError("limit reached"))
    with pytest.raises(InstagramReelPendingError, match="limit"):
        make(client).deliver(identifier)
    row = _ledger(db, identifier)
    assert row["state"] == "container" and row["publish_started_at"] is None
    assert not client.made("publish")


def test_no_fresh_authority_sends_nothing(setup):
    db, identifier, clock, _, make = setup
    client = Client()
    for authorize in (
        Mock(side_effect=ValueError("authority unavailable")),
        Mock(side_effect=lambda i: _proof(i, clock, account="999")),
        Mock(side_effect=lambda i: _proof(i + 1, clock)),
    ):
        with pytest.raises(InstagramReelAuthorizationError):
            make(client, authorize=authorize).deliver(identifier)
    db.execute(
        "INSERT INTO platform_pauses (platform, paused_at) VALUES ('instagram', ?)",
        (START.isoformat(),),
    )
    db.commit()
    with pytest.raises(InstagramReelAuthorizationError):
        make(client).deliver(identifier)
    assert client.calls == [] and _ledger(db, identifier) is None


def test_a_caption_instagram_would_refuse_and_a_file_out_of_spec_send_nothing(setup):
    db, identifier, clock, _, make = setup
    client = Client()
    long = Mock(side_effect=lambda i: _proof(i, clock, caption="x" * 2201))
    with pytest.raises(InstagramReelNotPostedError, match="2200"):
        make(client, authorize=long).deliver(identifier)
    other = enqueue(db, "media-bridge-r2", 0, "instagram", "ig-handoff")

    def refuse(data):
        raise ReelsSpecError("frame rate 12 fps under 23")

    proof = Mock(side_effect=lambda i: replace(_proof(i, clock), plan_sha256="d" * 64))
    with pytest.raises(InstagramReelNotPostedError, match="in-spec"):
        make(client, authorize=proof, prepare=refuse).deliver(other)
    assert not client.made("create")


def test_a_refused_token_holds_as_auth_blocked(setup):
    _, identifier, _, _, make = setup
    client = Client()
    client.create_container = Mock(side_effect=InstagramAuthBlockedError("token"))
    with pytest.raises(InstagramReelAuthBlockedError):
        make(client).deliver(identifier)
    assert not client.made("publish")


def test_the_real_graph_client_makes_exactly_these_calls(setup):
    """The Graph calls the bridge's fakes pin (its runtime tests): the duplicate
    read, the container, the upload, its status, the limit read, the publish, then
    the confirming read (which gives the permalink)."""
    db, identifier, _, _, make = setup
    reel = [live(CAPTION)]
    session = StrictSession(
        {
            ("GET", f"{GRAPH}/222/media"): [{"data": []}, {"data": reel}],
            ("POST", f"{GRAPH}/222/media"): [{"id": "17901", "uri": UPLOAD}],
            ("POST", UPLOAD): [{"success": True}],
            ("GET", f"{GRAPH}/17901"): [{"status_code": "FINISHED", "id": "17901"}],
            ("GET", f"{GRAPH}/222/content_publishing_limit"): [
                {"data": [{"quota_usage": 1, "config": {"quota_total": 50}}]}
            ],
            ("POST", f"{GRAPH}/222/media_publish"): [{"id": "18000"}],
        }
    )
    receipt = make(InstagramReelsAdapter(CREDS, session=session)).deliver(identifier)
    assert receipt.media_id == "18000"
    assert session.sent == [
        ("GET", f"{GRAPH}/222/media"),
        ("POST", f"{GRAPH}/222/media"),
        ("POST", UPLOAD),
        ("GET", f"{GRAPH}/17901"),
        ("GET", f"{GRAPH}/222/content_publishing_limit"),
        ("POST", f"{GRAPH}/222/media_publish"),
        ("GET", f"{GRAPH}/222/media"),
    ]
    assert receipt.permalink == reel[0]["permalink"], "read off the confirming read"


def test_a_caption_over_instagrams_hashtag_cap_sends_nothing(setup):
    """Five hashtags go out; six are refused before any call (never trimmed here)."""
    db, identifier, clock, _, make = setup
    client = Client()
    six = "Out on the hill. #A #B #C #D #E #F"
    over = Mock(side_effect=lambda i: _proof(i, clock, caption=six))
    with pytest.raises(InstagramReelNotPostedError, match="6 hashtags"):
        make(client, authorize=over).deliver(identifier)
    assert client.calls == []
    assert _ledger(db, identifier)["state"] == "not_sent"
