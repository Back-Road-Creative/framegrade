"""A photo with no public address (a Picker photo) still gets its Facebook story.

Owner: every post goes to the Facebook and Instagram stories, every time. A
Picker photo has no public host, so its Facebook Page story uploads the approved
photo's own bytes: a multipart ``source`` to ``/{page}/photos`` with
``published=false``, then ``/{page}/photo_stories`` with that photo's id (Meta's
Page Stories API). Over a strict fake HTTP session that fails on any request it
was not scripted for, these tests pin the exact requests, that the bytes must
still match the approved sha256, and that a failing story step never touches the
published photo post, alerts once and never asks blindly again: a byte upload
that failed is asked again only on a later pass, after the surface is read, and
a story publish whose answer was lost is only ever read back.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
import requests

from gomoveshift.publishing import meta_story_clients as clients_mod
from gomoveshift.publishing import meta_surfaces as ms
from gomoveshift.publishing.queue import open_queue_db
from tests.test_day_reel_four_surfaces_e2e import CREDS, GRAPH, Response

JPEG = b"\xff\xd8\xff\xe0" + b"picker photo" * 64 + b"\xff\xd9"
SHA = hashlib.sha256(JPEG).hexdigest()
EMPTY = {"data": []}
PHOTOS, STORY = f"{GRAPH}/111/photos", f"{GRAPH}/111/photo_stories"


class Recording:
    """A strict fake session that also keeps each request's keyword arguments."""

    def __init__(self, answers):
        self.answers, self.sent = answers, []

    def _call(self, method, url, kwargs):
        key = (method, url.split("?")[0])
        self.sent.append((*key, kwargs))
        queue = self.answers.get(key)
        assert queue, f"unexpected outbound call {key}"
        answer = queue.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer if isinstance(answer, Response) else Response(answer)

    def post(self, url, **kwargs):
        return self._call("POST", url, kwargs)

    def get(self, url, **kwargs):
        return self._call("GET", url, kwargs)

    def posts(self):
        return [(url, kw) for method, url, kw in self.sent if method == "POST"]


def _utc():
    return datetime.now(timezone.utc)


def _photo(tmp_path, data=JPEG, sha=SHA, url=None, minutes=2):
    path = tmp_path / "picker.jpg"
    path.write_bytes(data)
    return ms.Content(
        key="media-bridge-p1", kind="photo",
        feed={"facebook": ms.FeedPost("111_900", _utc() - timedelta(minutes=minutes))},
        match_texts=("Picked from Google Photos",), image_url=url,
        image_path=path, image_sha256=sha,
    )  # fmt: skip


def _session(*, stories=4, photos=({"id": "5150"},), story=({"success": True, "post_id": "8080"},)):
    return Recording(
        {
            ("GET", f"{GRAPH}/111/stories"): [EMPTY] * stories,
            ("GET", f"{GRAPH}/111/posts"): [EMPTY] * 4,
            ("POST", PHOTOS): list(photos),
            ("POST", STORY): list(story),
        }
    )


def _pass(db, content, session, alerts, now=_utc):
    client = clients_mod.FacebookStoryClient(CREDS, session=session)
    return ms.post_stories(
        db, [content], surfaces=ms.parse_surfaces(None), clients={"facebook": client},
        alert=alerts.append, now=now,
    )  # fmt: skip


def _no_feed_write(session):
    """The published photo post itself is never posted again, changed or deleted."""
    for method, url, kwargs in session.sent:
        assert method in ("GET", "POST"), (method, url)
        if method == "POST":
            assert url in (PHOTOS, STORY), url
        if url == PHOTOS:
            assert kwargs["data"]["published"] == "false"


def test_a_picker_photo_story_uploads_the_approved_bytes_unpublished(tmp_path):
    db, alerts = open_queue_db(tmp_path), []
    session = _session()
    result = _pass(db, _photo(tmp_path), session, alerts)
    assert result.posted == 1 and not alerts
    (upload, upload_kw), (story, story_kw) = session.posts()
    assert (upload, story) == (PHOTOS, STORY)
    assert upload_kw["files"] == {"source": ("photo.jpg", JPEG, "image/jpeg")}
    assert upload_kw["data"] == {"published": "false", "access_token": "tok"}
    assert "url" not in upload_kw["data"]
    assert story_kw["data"] == {"photo_id": "5150", "access_token": "tok"}
    mark = ms.recorded(db, "media-bridge-p1", "facebook_story")
    assert (mark["state"], mark["post_id"]) == (ms.LIVE, "8080")
    _no_feed_write(session)


def test_a_photo_with_a_public_address_keeps_the_url_upload(tmp_path):
    db, alerts = open_queue_db(tmp_path), []
    session = _session()
    hosted = "https://gomoveshift.com/journal-photo/a-trip/0123456789abcdef.jpg"
    _pass(db, _photo(tmp_path, url=hosted), session, alerts)
    (_, upload_kw), _ = session.posts()
    assert "files" not in upload_kw
    assert upload_kw["data"] == {"url": hosted, "published": "false", "access_token": "tok"}


@pytest.mark.parametrize(
    "data, sha, why",
    [
        (JPEG + b"x", SHA, "no longer matches the approved photo"),
        (b"\x89PNG" + JPEG, hashlib.sha256(b"\x89PNG" + JPEG).hexdigest(), "not a JPEG"),
        (None, None, "needs the approved photo's sha256"),
    ],
)
def test_a_photo_that_is_not_the_approved_jpeg_is_refused_with_no_post(tmp_path, data, sha, why):
    db, alerts, session = open_queue_db(tmp_path), [], _session()
    content = _photo(tmp_path, data=data if data is not None else JPEG, sha=sha)
    _pass(db, content, session, alerts)
    _pass(db, content, session, alerts)  # refused for good: never asked again
    assert session.posts() == []
    assert len(alerts) == 1 and alerts[0].startswith(ms.FAILED_PREFIX) and why in alerts[0]
    assert ms.recorded(db, "media-bridge-p1", "facebook_story")["state"] == ms.REFUSED


def test_a_photo_over_ten_megabytes_is_refused_with_no_post(tmp_path, monkeypatch):
    monkeypatch.setattr(clients_mod, "FB_PHOTO_STORY_MAX_BYTES", len(JPEG) - 1)
    db, alerts, session = open_queue_db(tmp_path), [], _session()
    _pass(db, _photo(tmp_path), session, alerts)
    assert session.posts() == [] and len(alerts) == 1 and "at most" in alerts[0]


def test_the_photo_story_size_limit_is_metas_ten_megabytes():
    assert clients_mod.FB_PHOTO_STORY_MAX_BYTES == 10 * 1024 * 1024


def test_a_photo_with_neither_address_nor_file_is_refused(tmp_path):
    db, alerts, session = open_queue_db(tmp_path), [], _session()
    content = ms.Content(
        key="media-bridge-p1", kind="photo",
        feed={"facebook": ms.FeedPost("111_900", _utc() - timedelta(minutes=2))},
    )  # fmt: skip
    _pass(db, content, session, alerts)
    assert session.posts() == [] and len(alerts) == 1
    assert "public address or its approved file" in alerts[0]


@pytest.mark.parametrize(
    "failure",
    [
        requests.exceptions.ConnectionError("connection reset"),
        Response({"error": {"code": 1, "message": "boom"}}, status=500),
        Response({"success": True}),  # answered, but with no photo id
    ],
)
def test_a_failed_byte_upload_is_never_asked_again_in_the_same_pass(tmp_path, failure):
    db, alerts = open_queue_db(tmp_path), []
    session = _session(stories=8, photos=(failure, {"id": "5151"}))
    first = _pass(db, _photo(tmp_path), session, alerts)
    assert [url for url, _ in session.posts()] == [PHOTOS], "one upload, no blind retry"
    assert first.posted == 0 and ms.recorded(db, "media-bridge-p1", "facebook_story") is None
    assert len(alerts) == 1 and alerts[0].startswith(ms.FAILED_PREFIX)
    assert "failed once; asked again on the next story pass" in alerts[0]
    before = len(session.sent)
    second = _pass(db, _photo(tmp_path), session, alerts)  # the next pass: reads first
    reads = [(m, u) for m, u, _ in session.sent[before:]][:3]
    assert reads == [
        ("GET", f"{GRAPH}/111/stories"),
        ("GET", f"{GRAPH}/111/posts"),
        ("GET", f"{GRAPH}/111/stories"),
    ]
    assert second.posted == 1 and len(alerts) == 1, "alerted once"
    _no_feed_write(session)


def test_a_story_publish_with_no_answer_is_read_back_and_posted_again_once(tmp_path):
    """The publish call's answer is lost: nothing is sent again until the account
    is read after ``VERIFY_WINDOW``; it shows no story from that attempt, so the
    story is posted once more, and never again (owner, 2026-12-06)."""
    db, alerts = open_queue_db(tmp_path), []
    lost = requests.exceptions.ReadTimeout("read timed out")
    session = _session(
        stories=8, photos=({"id": "5150"}, {"id": "5151"}),
        story=(lost, {"success": True, "post_id": "8081"}),
    )  # fmt: skip
    _pass(db, _photo(tmp_path), session, alerts)
    assert ms.recorded(db, "media-bridge-p1", "facebook_story")["state"] == ms.UNCONFIRMED
    assert len(session.posts()) == 2
    _pass(db, _photo(tmp_path), session, alerts)  # too soon to judge: only read
    assert len(session.posts()) == 2, "not sent again before the account is read"
    later = lambda: _utc() + ms.VERIFY_WINDOW  # noqa: E731
    _pass(db, _photo(tmp_path), session, alerts, now=later)
    _pass(db, _photo(tmp_path), session, alerts, now=later)
    assert len(session.posts()) == 4, "posted again exactly once"
    assert ms.recorded(db, "media-bridge-p1", "facebook_story")["post_id"] == "8081"
    assert len(alerts) == 1 and "answer was lost" in alerts[0]
    _no_feed_write(session)


def test_a_refused_token_on_the_upload_pauses_facebook_and_records_nothing(tmp_path):
    db, alerts, paused = open_queue_db(tmp_path), [], []
    refused = Response({"error": {"code": 190, "message": "expired"}}, status=400)
    session = _session(photos=(refused,))
    client = clients_mod.FacebookStoryClient(CREDS, session=session)
    ms.post_stories(
        db, [_photo(tmp_path)], surfaces=ms.parse_surfaces(None), clients={"facebook": client},
        alert=alerts.append, now=_utc, pause=lambda p, exc: paused.append(p),
    )  # fmt: skip
    assert paused == ["facebook"] and not alerts
    assert ms.recorded(db, "media-bridge-p1", "facebook_story") is None


def test_the_photo_step_takes_the_file_and_the_requests_approved_sha(tmp_path):
    db, alerts = open_queue_db(tmp_path), []
    path = tmp_path / "picker.jpg"
    path.write_bytes(JPEG)
    session = _session()
    client = clients_mod.FacebookStoryClient(CREDS, session=session)
    step = ms.photo_story_step(
        db, "facebook", client=client, alert=alerts.append,
        image_url=lambda row: None, image_file=lambda row: path,
    )  # fmt: skip
    live = (_utc() - timedelta(minutes=2)).isoformat()
    row = {"project_name": "media-bridge-p2", "platform_post_id": "111_901", "published_at": live}
    result = step(row, {"caption": "Picked", "media_sha256": SHA})
    assert result.posted == 1 and not alerts
    assert session.posts()[0][1]["files"]["source"][1] == JPEG
    (content,) = ms.photo_contents(db, _utc())  # the recurring pass has the file too
    assert (content.image_path, content.image_sha256, content.image_url) == (path, SHA, None)


def test_a_photo_set_story_takes_the_first_approved_sha(tmp_path):
    db, built = open_queue_db(tmp_path), []

    class Spy:
        def read_stories(self):
            return []

        def read_feed(self, kind):
            return []

        def publish_story(self, content):
            built.append(content)
            return "s1"

    step = ms.photo_story_step(
        db, "facebook", client=Spy(), alert=print, image_file=lambda row: tmp_path / "a.jpg"
    )
    live = (_utc() - timedelta(minutes=2)).isoformat()
    row = {"project_name": "media-bridge-p3", "platform_post_id": "111_902", "published_at": live}
    step(row, {"caption": "Set", "media_sha256s": ["a" * 64, "b" * 64]})
    assert built[0].image_sha256 == "a" * 64 and built[0].image_path == tmp_path / "a.jpg"


def test_a_ledger_made_before_the_file_columns_gains_them_and_keeps_its_rows(tmp_path):
    db = sqlite3.connect(tmp_path / "old.sqlite3")
    db.executescript(
        """CREATE TABLE meta_story_photos (
            content_key TEXT NOT NULL, platform TEXT NOT NULL, post_id TEXT NOT NULL,
            live_at TEXT NOT NULL, image_url TEXT, caption TEXT NOT NULL DEFAULT '',
            noted_at TEXT NOT NULL, PRIMARY KEY (content_key, platform));"""
    )
    live = (_utc() - timedelta(minutes=5)).isoformat()
    db.execute(
        "INSERT INTO meta_story_photos VALUES ('old-1','facebook','111_1',?,'https://x/y.jpg','c',?)",
        (live, live),
    )
    db.commit()
    ms.init_ledger(db)
    ms.init_ledger(db)  # twice: nothing more to add
    columns = [row[1] for row in db.execute("PRAGMA table_info(meta_story_photos)")]
    assert columns[-2:] == list(ms.PHOTO_FILE_COLUMNS)
    (old,) = ms.photo_contents(db, _utc())
    assert (old.image_url, old.image_path, old.image_sha256) == ("https://x/y.jpg", None, None)
    ms.enroll_photo(db, _photo(tmp_path), "facebook", _utc())
    found = {c.key: c for c in ms.photo_contents(db, _utc())}
    assert found["media-bridge-p1"].image_sha256 == SHA
    ms.enroll_photo(  # a later call without the file keeps it
        db, ms.Content(**{**_photo(tmp_path).__dict__, "image_path": None, "image_sha256": None}),
        "facebook", _utc(),
    )  # fmt: skip
    found = {c.key: c for c in ms.photo_contents(db, _utc())}
    assert found["media-bridge-p1"].image_path == tmp_path / "picker.jpg"
