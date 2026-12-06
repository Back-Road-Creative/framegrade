"""The media bridge's reel as a YouTube Short: uploaded once, read back, never resent.

Owner, 2026-12-05: every reel goes to Facebook, Instagram and YouTube Shorts,
enforced in code. ``YouTubeShortDelivery`` uploads the bridge's approved reel
through the existing uploader, with the day reels' text and privacy, the
bridge's authority and a ledger (proof and receipt). Fakes only: no request
leaves the test.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from google.auth.exceptions import RefreshError

from gomoveshift.operator_hold import PublishHeldError
from gomoveshift.pipeline.drive_phases.youtube_uploader import YouTubeUploader
from gomoveshift.pipeline.exceptions import YouTubeQuotaError
from gomoveshift.pipeline.final_text_record import PublicationGateError
from gomoveshift.publishing import day_reels
from gomoveshift.publishing import youtube_short_delivery as mod
from gomoveshift.publishing.queue import enqueue, open_queue_db
from gomoveshift.publishing.youtube_short_delivery import (
    AuthorizedYouTubeShort,
    YouTubeShortAuthBlockedError,
    YouTubeShortAuthorizationError,
    YouTubeShortDelivery,
    YouTubeShortHeldError,
    YouTubeShortNotPostedError,
    YouTubeShortPendingError,
    youtube_short_attempt,
)

VIDEO = b"exact-approved-reel-bytes"
SHA = hashlib.sha256(VIDEO).hexdigest()
CAPTION = "Walked out the Sheep's Head to the lighthouse at dusk\n\n#ireland #westcork"
TITLE = "Walked out the Sheep's Head to the lighthouse at dusk"
CHANNEL = "UC" + "a" * 22
OTHER_CHANNEL = "UC" + "b" * 22
START = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
VIDEO_ID = "abcdefghijk"


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now


def _call(value):
    return SimpleNamespace(execute=lambda: value() if callable(value) else value)


class Service:
    """The YouTube Data API as the uploader's service shows it: the token's
    channel, its uploads (newest first) and ``videos.list`` by id."""

    def __init__(self, client):
        self.client = client

    def channels(self):
        def list_(part, mine, **_):
            self.client.calls.append(("channels", part))
            if self.client.read_error is not None:
                raise self.client.read_error
            if part == "id":
                return _call({"items": [{"id": self.client.channel}]})
            return _call({"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]})

        return SimpleNamespace(list=list_)

    def playlistItems(self):  # noqa: N802 - the API's name
        def list_(**_):
            ids = [u["id"] for u in self.client.uploads]
            return _call({"items": [{"contentDetails": {"videoId": i}} for i in ids]})

        return SimpleNamespace(list=list_)

    def videos(self):
        def list_(part, id, **_):  # noqa: A002 - the API's name
            self.client.calls.append(("videos", id))
            if self.client.read_error is not None:
                raise self.client.read_error
            wanted = id.split(",")
            items = [
                {
                    "id": u["id"],
                    "snippet": {"title": u["title"], "publishedAt": u["at"]},
                    "status": {"privacyStatus": "public"},
                    "contentDetails": {"duration": "PT30S"},
                }
                for u in self.client.uploads
                if u["id"] in wanted
            ]
            return _call({"items": items})

        return SimpleNamespace(list=list_)


class Uploader:
    """A scripted ``YouTubeUploader``: records every upload, sends nothing."""

    def __init__(self, *, uploads=(), fail=None, answer=VIDEO_ID, listed=True):
        self.calls, self.uploads = [], list(uploads)
        self.fail, self.answer, self.listed = fail, answer, listed
        self.channel, self.read_error, self.build_error = CHANNEL, None, None

    def _build_service(self):
        if self.build_error is not None:
            raise self.build_error
        return Service(self)

    def upload_video(self, path, **kwargs):
        self.calls.append(("upload", path.name, hashlib.sha256(path.read_bytes()).hexdigest()))
        self.sent = kwargs
        if isinstance(self.fail, BaseException):
            error, self.fail = self.fail, None
            if getattr(error, "landed", False):
                self.uploads.insert(0, upload(VIDEO_ID, kwargs["title"]))
            raise error
        if self.listed:
            self.uploads.insert(0, upload(self.answer, kwargs["title"]))
        return self.answer

    def made(self, kind):
        return [c for c in self.calls if c[0] == kind]


def upload(video_id, title, when=START):
    return dict(id=video_id, title=title, at=when.strftime("%Y-%m-%dT%H:%M:%SZ"))


def media(width=1080, height=1920, seconds=30.0):
    return SimpleNamespace(width=width, height=height, duration_seconds=seconds)


def _proof(identifier, clock, **changes):
    value = AuthorizedYouTubeShort(
        delivery_id=identifier, queue_plan_hash="yt-handoff", plan_sha256="a" * 64,
        receipt_sha256="b" * 64, nonce="c" * 64, item_index=0, channel_id=CHANNEL,
        caption=CAPTION, media_sha256=SHA, video_bytes=VIDEO, recording_date="2026-12-04",
        scheduled_at=clock() - timedelta(minutes=5),
        not_before=clock() - timedelta(seconds=1), not_after=clock() + timedelta(hours=1),
        valid_until=clock() + timedelta(minutes=10), kind="VIDEO", audience="public",
        media_purpose="publication_master",
    )  # fmt: skip
    return replace(value, **changes)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    clock = Clock()
    db = open_queue_db(tmp_path)
    identifier = enqueue(db, "media-bridge-r1", 0, "youtube", "yt-handoff")
    monkeypatch.setattr(mod, "refuse_if_held", lambda: None)

    def make(client, *, authorize=None, probe=None, **changes):
        authorize = authorize or Mock(side_effect=lambda i: _proof(i, clock, **changes))
        return YouTubeShortDelivery(
            db, client, authorize=authorize, clock=clock, probe=probe or (lambda _: media())
        )

    return db, identifier, clock, make


def state(db, identifier):
    row = youtube_short_attempt(db, identifier)
    return None if row is None else row["state"]


def test_the_reel_goes_up_once_as_a_short_with_the_day_reels_text(setup):
    db, identifier, clock, make = setup
    client = Uploader()
    receipt = make(client).deliver(identifier)
    ((_, name, sent_sha),) = client.made("upload")
    assert name == day_reels.RENDER_NAME and sent_sha == SHA, "the approved reel's own bytes"
    plain = day_reels.without_bio(CAPTION)
    assert client.sent == dict(
        title=day_reels.youtube_title(plain, "2026-12-04"),
        description=day_reels.youtube_short_description(plain),
        tags=list(day_reels.youtube_tags(plain)),
        category_id="2",
        publish_at=None,
        privacy="public",  # its slot has come, as a day reel's
        recording_date="2026-12-04",
    )
    assert client.sent["title"] == TITLE
    assert client.sent["description"].endswith("#Shorts")
    assert receipt.video_id == VIDEO_ID and receipt.evidence == "upload_confirmed"
    assert receipt.url == f"https://youtu.be/{VIDEO_ID}"
    assert receipt.privacy == "public" and receipt.channel_id == CHANNEL
    assert state(db, identifier) == mod.PUBLISHED
    # Delivered again: the stored receipt, never a second upload.
    assert make(client).deliver(identifier) == receipt
    assert len(client.made("upload")) == 1


def test_a_later_slot_goes_up_private_with_its_publish_time(setup):
    db, identifier, clock, make = setup
    client = Uploader()
    slot = clock() + timedelta(hours=3)
    receipt = make(client, scheduled_at=slot).deliver(identifier)
    assert client.sent["privacy"] == "private" and client.sent["publish_at"] == slot
    assert receipt.privacy == "private" and receipt.publish_at == slot.isoformat()


def test_the_bio_line_is_instagrams_alone(setup):
    db, identifier, clock, make = setup
    client = Uploader()
    caption = f"Lighthouse at dusk\n\n{day_reels.BIO_LINE}"
    make(client, caption=caption).deliver(identifier)
    assert day_reels.BIO_LINE not in client.sent["description"]


@pytest.mark.parametrize(
    "probed, why",
    [
        (media(width=1920, height=1080), "landscape"),
        (media(seconds=day_reels.MAX_SHORT_SECONDS + 1), "over 180s"),
    ],
)
def test_only_a_short_is_sent(setup, probed, why):
    db, identifier, clock, make = setup
    client = Uploader()
    with pytest.raises(YouTubeShortNotPostedError) as caught:
        make(client, probe=lambda _: probed).deliver(identifier)
    assert caught.value.state == mod.NOT_SENT and why in caught.value.reason
    assert client.calls == [] and state(db, identifier) == mod.NOT_SENT
    # Settled: never asked again, nothing sent.
    with pytest.raises(YouTubeShortNotPostedError):
        make(client).deliver(identifier)
    assert client.calls == []


def test_a_square_reel_is_a_short(setup):
    db, identifier, clock, make = setup
    client = Uploader()
    make(client, probe=lambda _: media(width=1080, height=1080)).deliver(identifier)
    assert len(client.made("upload")) == 1


def test_an_unreadable_file_is_not_sent(setup):
    db, identifier, clock, make = setup
    client = Uploader()

    def broken(_):
        raise RuntimeError("ffprobe failed")

    with pytest.raises(YouTubeShortNotPostedError, match="could not be read"):
        make(client, probe=broken).deliver(identifier)
    assert client.calls == []


def test_a_title_already_on_the_channel_is_never_sent_again(setup):
    db, identifier, clock, make = setup
    client = Uploader(uploads=[upload("zzzzzzzzzzz", TITLE, START - timedelta(days=1))])
    with pytest.raises(YouTubeShortNotPostedError) as caught:
        make(client).deliver(identifier)
    assert caught.value.state == mod.ALREADY_LIVE and "zzzzzzzzzzz" in caught.value.reason
    assert client.made("upload") == []


def test_another_channels_token_sends_nothing(setup):
    db, identifier, clock, make = setup
    client = Uploader()
    client.channel = OTHER_CHANNEL
    with pytest.raises(YouTubeShortAuthorizationError):
        make(client).deliver(identifier)
    assert client.made("upload") == [] and state(db, identifier) is None


@pytest.mark.parametrize(
    "bad",
    [
        dict(media_sha256="d" * 64),
        dict(channel_id="not-a-channel"),
        dict(queue_plan_hash="other"),
        dict(recording_date="04/12/2026"),
        dict(kind="PHOTO"),
        dict(scheduled_at=datetime(2026, 12, 5, 12, 0)),
    ],
)
def test_no_fresh_exact_authority_sends_nothing(setup, bad):
    db, identifier, clock, make = setup
    client = Uploader()
    with pytest.raises(YouTubeShortAuthorizationError):
        make(client, **bad).deliver(identifier)
    assert client.calls == [] and state(db, identifier) is None


def test_a_paused_youtube_sends_nothing(setup):
    db, identifier, clock, make = setup
    with db:
        db.execute(
            "INSERT INTO platform_pauses (platform, reason, paused_at) VALUES "
            "('youtube', 'token refused', '2026-12-05T11:00:00+00:00')"
        )
    client = Uploader()
    with pytest.raises(YouTubeShortAuthorizationError):
        make(client).deliver(identifier)
    assert client.calls == []


def test_a_hashtag_only_caption_names_the_filmed_day(setup):
    db, identifier, clock, make = setup
    client = Uploader()
    make(client, caption="#ireland").deliver(identifier)
    assert client.sent["title"] == "GoMoveShift day reel, 04 Dec 2026"


def test_with_no_words_and_no_filmed_day_there_is_no_title(setup):
    db, identifier, clock, make = setup
    client = Uploader()
    with pytest.raises(YouTubeShortNotPostedError, match="no YouTube Short text"):
        make(client, caption="#ireland", recording_date=None).deliver(identifier)
    assert client.calls == []


def test_a_lost_answer_is_found_among_the_newest_uploads_never_resent(setup):
    db, identifier, clock, make = setup
    lost = ConnectionError("socket closed")
    lost.landed = True  # the insert reached YouTube; its answer did not come back
    client = Uploader(fail=lost)
    receipt = make(client).deliver(identifier)
    assert receipt.video_id == VIDEO_ID and receipt.evidence == "found_after_unknown"
    assert len(client.made("upload")) == 1
    assert state(db, identifier) == mod.PUBLISHED


def test_a_lost_answer_not_found_is_read_until_settled_unconfirmed(setup):
    db, identifier, clock, make = setup
    client = Uploader(fail=ConnectionError("socket closed"))
    delivery = make(client)
    with pytest.raises(YouTubeShortPendingError, match="read again later"):
        delivery.deliver(identifier)
    assert state(db, identifier) == mod.UPLOAD_UNKNOWN
    with pytest.raises(YouTubeShortPendingError):
        delivery.deliver(identifier)  # reads only
    clock.now += mod.RECONCILE_WINDOW + timedelta(minutes=1)
    with pytest.raises(YouTubeShortNotPostedError) as caught:
        delivery.reconcile(identifier)
    assert caught.value.state == mod.UNCONFIRMED
    assert len(client.made("upload")) == 1, "an unknown insert is never sent again"


def test_an_upload_older_than_the_attempt_or_held_by_another_is_never_adopted(setup):
    db, identifier, clock, make = setup
    client = Uploader(fail=ConnectionError("socket closed"))
    delivery = make(client)
    with pytest.raises(YouTubeShortPendingError):
        delivery.deliver(identifier)
    # Same title: one from before the attempt, one another attempt holds.
    client.uploads.append(upload("olderxxxxxx", TITLE, START - timedelta(hours=1)))
    client.uploads.insert(0, upload("ownedxxxxxx", TITLE))
    with db:
        db.execute(
            "INSERT INTO youtube_short_attempts (delivery_id,plan_sha256,item_index,"
            "channel_id,binding,binding_sha256,state,video_id) "
            "VALUES (999,'x',9,?,'{}','x','published','ownedxxxxxx')",
            (CHANNEL,),
        )
    with pytest.raises(YouTubeShortPendingError):
        delivery.reconcile(identifier)
    assert state(db, identifier) == mod.UPLOAD_UNKNOWN


def test_an_id_youtube_does_not_list_is_read_back_not_published(setup):
    db, identifier, clock, make = setup
    client = Uploader(listed=False)
    with pytest.raises(YouTubeShortPendingError):
        make(client).deliver(identifier)
    assert youtube_short_attempt(db, identifier)["video_id"] == VIDEO_ID
    client.uploads.insert(0, upload(VIDEO_ID, TITLE))
    assert make(client).reconcile(identifier).evidence == "upload_confirmed"


@pytest.mark.parametrize(
    "refusal",
    [
        YouTubeQuotaError(reason="uploadLimitExceeded", status_code=400),
        PublicationGateError("publication_gate: final_text_bind_off"),
    ],
)
def test_an_upload_refused_before_sending_is_not_sent_and_said_once(setup, refusal):
    db, identifier, clock, make = setup
    client = Uploader(fail=refusal)
    with pytest.raises(YouTubeShortNotPostedError) as caught:
        make(client).deliver(identifier)
    assert caught.value.state == mod.NOT_SENT and "nothing uploaded" in caught.value.reason
    with pytest.raises(YouTubeShortNotPostedError):
        make(client).deliver(identifier)
    assert len(client.made("upload")) == 1


def test_the_operator_hold_sends_nothing_and_the_attempt_carries_on_later(setup, monkeypatch):
    db, identifier, clock, make = setup
    client = Uploader()

    def held():
        raise PublishHeldError("operator hold: publish-hold")

    monkeypatch.setattr(mod, "refuse_if_held", held)
    with pytest.raises(YouTubeShortHeldError):
        make(client).deliver(identifier)
    assert client.made("upload") == [] and state(db, identifier) is None
    # The hold lands between that check and the insert: back to where it was.
    monkeypatch.setattr(mod, "refuse_if_held", lambda: None)
    client.fail = PublishHeldError("operator hold: publish-hold")
    with pytest.raises(YouTubeShortHeldError):
        make(client).deliver(identifier)
    assert state(db, identifier) == mod.START
    assert make(client).deliver(identifier).video_id == VIDEO_ID
    assert len(client.made("upload")) == 2  # the held one never reached the insert


def test_a_refused_token_is_told_apart(setup):
    db, identifier, clock, make = setup
    client = Uploader()
    client.build_error = RefreshError("invalid_grant")
    with pytest.raises(YouTubeShortAuthBlockedError):
        make(client).deliver(identifier)
    assert client.made("upload") == [] and state(db, identifier) is None
    # Refused at the insert: unknown, so only read back.
    client.build_error = None
    client.fail = RefreshError("invalid_grant")
    with pytest.raises(YouTubeShortAuthBlockedError):
        make(client).deliver(identifier)
    assert state(db, identifier) == mod.UPLOAD_UNKNOWN


def test_a_failed_read_before_the_upload_sends_nothing(setup):
    db, identifier, clock, make = setup
    client = Uploader()
    client.read_error = OSError("timed out")
    with pytest.raises(YouTubeShortPendingError):
        make(client).deliver(identifier)
    assert client.made("upload") == [] and state(db, identifier) is None


def test_a_tampered_ledger_holds(setup):
    db, identifier, clock, make = setup
    client = Uploader()
    make(client).deliver(identifier)
    with db:
        db.execute("UPDATE youtube_short_attempts SET video_id='zzzzzzzzzzz'")
    with pytest.raises(YouTubeShortPendingError, match="inconsistent"):
        make(client).deliver(identifier)


def test_the_uploader_takes_an_already_decrypted_token_in_memory(tmp_path):
    fake = "fake-refresh"
    token = {"refresh_token": fake, "client_id": "fake-client"}
    uploader = YouTubeUploader(tmp_path / "nowhere", credentials=token)
    assert uploader._load_credentials() == token
    token.clear()
    assert uploader._load_credentials()["refresh_token"] == fake, "a copy, held in memory"
