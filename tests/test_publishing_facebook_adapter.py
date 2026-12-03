"""Tests for the Facebook Reels adapter: no network (Mock session), no real SOPS call."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
import requests
from test_publishing_models import _record

from gomoveshift.publishing.facebook_adapter import (
    FacebookAuthBlockedError,
    FacebookFinishUnknownError,
    FacebookPermanentError,
    FacebookReelsAdapter,
    FacebookRetryableError,
    READBACK_TRIES,
    READBACK_WAIT_S,
    FacebookShortsAdapter,
    ScheduleWindowError,
    UnsafeUploadHostError,
    UploadHandle,
    _raise_for_graph_error,
)
from gomoveshift.publishing.models import FacebookPayload
from gomoveshift.publishing.queue import (
    PUBLISHED_AT_PLATFORM_RECONCILED as PLATFORM,
    enqueue,
    find_delivery,
    open_queue_db,
    transition,
)

FAKE_TOKEN = "EAABsecrettoken12345"  # noqa: S105 — test fixture, not a real credential
CREDS = {"page_id": "page-1", "page_access_token": FAKE_TOKEN, "graph_version": "v21.0"}
HANDLE = UploadHandle(video_id="v-1", upload_url="https://rupload.facebook.com/x")

#: Shape of a Graph v21.0 ``GET /<video-id>`` answer for a published video.
#: Two things a hand-written fixture tends to get wrong: ``video_status`` reads ``ready``
#: and NEVER ``PUBLISHED`` (the publish outcome lives under
#: ``publishing_phase.publish_status``), and ``permalink_url`` comes back
#: RELATIVE. Both are load-bearing — see the adapter's reconcile path.
LIVE_STATUS_BODY = {
    "id": "v-1",
    "status": {
        "video_status": "ready",
        "uploading_phase": {"status": "complete", "bytes_transferred": 59742853},
        "processing_phase": {"status": "complete"},
        "publishing_phase": {"status": "complete", "publish_status": "published"},
        "copyright_check_status": {"status": "complete", "matches_found": False},
    },
    "permalink_url": "/reel/v-1/",
    "post_id": "100000000000002_100000000000003",
    "published": True,
}
REEL_URL = "https://www.facebook.com/reel/v-1/"


def _resp(status_code=200, body=None):
    return Mock(status_code=status_code, json=Mock(return_value=body or {}))


def test_start_upload_finish_sends_description_and_video_state():
    session = Mock(
        post=Mock(
            side_effect=[
                _resp(200, {"video_id": "v-1", "upload_url": "https://rupload.facebook.com/x"}),
                _resp(200, {}),
                _resp(200, {"success": True, "post_id": "p-1"}),
            ]
        )
    )
    adapter = FacebookReelsAdapter(CREDS, session=session)
    start = adapter.start_upload()
    assert start.video_id == "v-1"
    adapter.upload_video(start.upload_url, b"bytes")
    result = adapter.finish_upload(
        start, FacebookPayload(description="hello world"), video_state="DRAFT"
    )
    assert result["video_id"] == "v-1"
    _, kwargs = session.post.call_args
    assert kwargs["data"]["description"] == "hello world"
    assert kwargs["data"]["video_state"] == "DRAFT"


@pytest.mark.parametrize("lead", [timedelta(minutes=5), timedelta(days=30)])
def test_out_of_window_scheduled_time_is_refused(lead):
    session = Mock()
    adapter = FacebookReelsAdapter(CREDS, session=session)
    with pytest.raises(ScheduleWindowError):
        adapter.finish_upload(
            HANDLE,
            FacebookPayload(description="x"),
            video_state="SCHEDULED",
            scheduled_publish_time=datetime.now(timezone.utc) + lead,
        )
    session.post.assert_not_called()


@pytest.mark.parametrize(
    "video_state,scheduled_at,expect_key",
    [
        ("SCHEDULED", lambda: datetime.now(timezone.utc) + timedelta(hours=1), True),
        ("DRAFT", lambda: None, False),
    ],
)
def test_scheduled_key_present_only_when_scheduled(video_state, scheduled_at, expect_key):
    session = Mock(post=Mock(return_value=_resp(200, {"success": True, "post_id": "p-1"})))
    adapter = FacebookReelsAdapter(CREDS, session=session)
    adapter.finish_upload(
        HANDLE,
        FacebookPayload(description="x"),
        video_state=video_state,
        scheduled_publish_time=scheduled_at(),
    )
    _, kwargs = session.post.call_args
    assert kwargs["data"]["video_state"] == video_state
    assert ("scheduled_publish_time" in kwargs["data"]) is expect_key


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://rupload.facebook.com/x",
        "https://evil.example.com/x",
        "https://rupload.facebook.com.evil.com/x",
        "https://user@evil.com/x",
    ],
)
def test_bad_upload_urls_refused_before_any_network_call(bad_url):
    session = Mock()
    adapter = FacebookReelsAdapter(CREDS, session=session)
    with pytest.raises(UnsafeUploadHostError):
        adapter.upload_video(bad_url, b"bytes")
    session.post.assert_not_called()


@pytest.mark.parametrize(
    "code,expected_exc",
    [
        (190, FacebookAuthBlockedError),
        (4, FacebookRetryableError),
        (9007, FacebookPermanentError),
    ],
)
def test_error_classification_maps_to_expected_exception(code, expected_exc):
    with pytest.raises(expected_exc):
        _raise_for_graph_error(400, {"error": {"code": code, "message": "x"}})


def test_no_token_leaks_into_raised_error_or_logs(caplog):
    caplog.set_level(logging.DEBUG)
    body = {"error": {"code": 190, "message": f"token {FAKE_TOKEN} expired"}}
    with pytest.raises(FacebookAuthBlockedError) as exc_info:
        _raise_for_graph_error(400, body)
    assert FAKE_TOKEN not in str(exc_info.value)
    session = Mock(
        post=Mock(return_value=_resp(200, {"video_id": "v-1", "upload_url": "https://x"}))
    )
    FacebookReelsAdapter(CREDS, session=session).start_upload()
    for record in caplog.records:
        assert FAKE_TOKEN not in record.getMessage()


def test_check_video_status_reads_the_publishing_phase_not_video_status():
    """A live reel reports ``video_status: ready`` forever. Keying "published"
    off that field made ``_reconcile`` blind to a reel Meta had already
    published, so a retry after a lost finish response would finish it a
    SECOND time — the duplicate this reconcile path exists to prevent."""
    session = Mock(get=Mock(return_value=_resp(200, LIVE_STATUS_BODY)))
    adapter = FacebookReelsAdapter(CREDS, session=session)
    result = adapter.check_video_status("v-1")
    assert result == {"published": True, "permalink": REEL_URL}
    _, kwargs = session.get.call_args
    assert kwargs["params"]["fields"] == "status,permalink_url"


def test_check_video_status_is_not_published_while_publishing_is_incomplete():
    body = {
        "status": {
            "video_status": "processing",
            "publishing_phase": {"status": "in_progress"},
        }
    }
    session = Mock(get=Mock(return_value=_resp(200, body)))
    adapter = FacebookReelsAdapter(CREDS, session=session)
    assert adapter.check_video_status("v-1") == {"published": False, "permalink": REEL_URL}


# --- Durable queue wiring ---


@pytest.fixture
def queue_conn(tmp_path):
    conn = open_queue_db(tmp_path / "seo")
    try:
        yield conn
    finally:
        conn.close()


def test_wiring_persists_video_id_and_permalink(queue_conn):
    """The permalink must land in the ``permalink`` COLUMN. ``transition``
    refuses every write once a row is terminal (queue.py), so a permalink
    fetched after the published transition can never be stored — a
    delivery once published to the page and the row kept
    ``permalink=NULL`` with no way to fill it. It is now derived from the
    video id and written in the same transition."""
    session = Mock(
        post=Mock(
            side_effect=[
                _resp(200, {"video_id": "v-1", "upload_url": "https://rupload.facebook.com/x"}),
                _resp(200, {}),
                _resp(200, {"success": True, "post_id": "p-1"}),
            ]
        ),
        get=Mock(return_value=_resp(200, LIVE_STATUS_BODY)),
    )
    reels = FacebookReelsAdapter(CREDS, session=session)
    adapter = FacebookShortsAdapter(reels, worker_id="w1")
    record = _record()
    delivery_id = enqueue(queue_conn, record.project_name, record.short_index, "facebook", "h1")

    result = adapter.publish(record, conn=queue_conn, delivery_id=delivery_id, video_bytes=b"x")

    assert result.video_id == "v-1"
    assert result.permalink == REEL_URL
    row = find_delivery(queue_conn, record.project_name, record.short_index, "facebook")
    assert row["status"] == "published"
    assert row["platform_upload_id"] == "v-1"
    assert row["platform_post_id"] == "v-1"  # bare video id, never packed JSON
    assert row["permalink"] == REEL_URL
    # The permalink is derived, not fetched. The one read is the read-back
    # that the reel went live; a miss there is an unknown, never a failure.
    assert session.get.call_count == 1


def test_finish_timeout_does_not_start_a_second_upload_session(queue_conn):
    first_session = Mock(
        post=Mock(
            side_effect=[
                _resp(200, {"video_id": "v-1", "upload_url": "https://rupload.facebook.com/x"}),
                _resp(200, {}),
                ConnectionError("lost response after Meta accepted the finish call"),
            ]
        ),
    )
    reels_first = FacebookReelsAdapter(CREDS, session=first_session)
    adapter_first = FacebookShortsAdapter(reels_first, worker_id="w1")
    record = _record()
    delivery_id = enqueue(queue_conn, record.project_name, record.short_index, "facebook", "h1")

    with pytest.raises(FacebookFinishUnknownError, match="unconfirmed"):
        adapter_first.publish(record, conn=queue_conn, delivery_id=delivery_id, video_bytes=b"x")
    start_calls = [
        c
        for c in first_session.post.call_args_list
        if isinstance(c.kwargs.get("data"), dict)
        and c.kwargs["data"].get("upload_phase") == "start"
    ]
    assert len(start_calls) == 1

    # Retry: the finish call actually succeeded server-side; the reel now
    # reports a complete publishing phase. No second upload session may be
    # started, and no second finish call.
    second_session = Mock(post=Mock(), get=Mock(return_value=_resp(200, LIVE_STATUS_BODY)))
    reels_second = FacebookReelsAdapter(CREDS, session=second_session)
    adapter_second = FacebookShortsAdapter(reels_second, worker_id="w1")

    result = adapter_second.publish(
        record, conn=queue_conn, delivery_id=delivery_id, video_bytes=b"x"
    )

    assert result.video_id == "v-1"
    assert result.permalink == REEL_URL
    second_session.post.assert_not_called()  # no second /video_reels start OR finish call
    row = find_delivery(queue_conn, record.project_name, record.short_index, "facebook")
    assert row["status"] == "published"
    assert row["permalink"] == REEL_URL


def test_realistic_full_envelope_drives_publish_and_caller(queue_conn):
    """Full-shape ``video_reels`` bodies — including a ``post_id`` field
    alongside ``success`` that this adapter deliberately never surfaces
    (see ``FacebookShortsAdapter`` docstring: the bare video id is the
    durable post id, never packed JSON) — drive both the low-level calls
    and their immediate caller. All three phases return flat single-object
    bodies per
    https://developers.facebook.com/docs/video-api/guides/reels-publishing
    (start/finish) and the standard Graph API single-object GET shape for
    ``check_video_status`` — never a ``data``-wrapped list envelope."""
    session = Mock(
        post=Mock(
            side_effect=[
                _resp(200, {"video_id": "v-1", "upload_url": "https://rupload.facebook.com/x"}),
                _resp(200, {}),
                _resp(200, {"success": True, "post_id": "p-1"}),
            ]
        ),
        get=Mock(return_value=_resp(200, LIVE_STATUS_BODY)),
    )
    reels = FacebookReelsAdapter(CREDS, session=session)
    adapter = FacebookShortsAdapter(reels, worker_id="w1")
    record = _record()
    delivery_id = enqueue(queue_conn, record.project_name, record.short_index, "facebook", "h1")

    result = adapter.publish(record, conn=queue_conn, delivery_id=delivery_id, video_bytes=b"x")

    assert result.video_id == "v-1"
    assert result.permalink == "https://www.facebook.com/reel/v-1/"


def test_wiring_reconciliation_skips_republish_when_post_id_already_persisted(queue_conn):
    session = Mock(post=Mock(), get=Mock())
    reels = FacebookReelsAdapter(CREDS, session=session)
    adapter = FacebookShortsAdapter(reels, worker_id="w1")
    record = _record()
    delivery_id = enqueue(queue_conn, record.project_name, record.short_index, "facebook", "h1")
    transition(queue_conn, delivery_id, "queued", "submitting")
    transition(queue_conn, delivery_id, "submitting", "uploaded", platform_upload_id="v-1")
    transition(
        queue_conn,
        delivery_id,
        "uploaded",
        "published",
        platform_post_id="v-1",
        published_at_source=PLATFORM,
    )

    result = adapter.publish(record, conn=queue_conn, delivery_id=delivery_id, video_bytes=b"x")

    assert result.video_id == "v-1"
    assert result.permalink is None  # not persisted; not re-fetched for a confirmed delivery
    session.post.assert_not_called()
    session.get.assert_not_called()  # already-published delivery: no live call needed at all


def test_http_200_with_error_body_is_classified_not_returned():
    """Same 200-with-error hazard as Instagram: without classifying it,
    start_upload returns a body with no video_id and the caller dies on a
    bare KeyError, which the dispatcher retries forever."""
    session = Mock()
    session.post.return_value = _resp(
        200,
        {
            "error": {
                "message": "Page does not have permission",
                "type": "OAuthException",
                "code": 200,
            }
        },
    )
    adapter = FacebookReelsAdapter(CREDS, session=session)
    with pytest.raises(FacebookPermanentError):
        adapter.start_upload()


def test_permanent_graph_error_leads_with_code_subcode_and_fbtrace():
    body = {"error": {"code": 100, "error_subcode": 33, "message": "m", "fbtrace_id": "SYNTHfb01"}}
    with pytest.raises(FacebookPermanentError) as exc_info:
        _raise_for_graph_error(400, body)
    assert str(exc_info.value).startswith("[graph http=400 code=100 subcode=33 fbtrace=SYNTHfb01] ")


@pytest.mark.parametrize(
    "video_state,scheduled",
    [
        ("DRAFT", None),
        ("UNKNOWN", None),
        ("SCHEDULED", None),
        ("PUBLISHED", datetime(2030, 1, 1, tzinfo=timezone.utc)),
        ("DRAFT", datetime(2030, 1, 1, tzinfo=timezone.utc)),
        ("SCHEDULED", datetime(2030, 1, 1)),
        ("SCHEDULED", datetime(2030, 1, 1, tzinfo=timezone.utc)),
    ],
)
def test_invalid_queued_intent_is_refused_before_lease_or_upload(
    queue_conn, video_state, scheduled
):
    session = Mock(
        post=Mock(
            side_effect=[
                _resp(200, {"video_id": "v-1", "upload_url": "https://rupload.facebook.com/x"}),
                _resp(200, {}),
                _resp(200, {"success": True}),
            ]
        ),
        get=Mock(),
    )
    adapter = FacebookShortsAdapter(FacebookReelsAdapter(CREDS, session=session))
    record = _record()
    delivery_id = enqueue(queue_conn, record.project_name, record.short_index, "facebook", "h1")
    before = dict(find_delivery(queue_conn, record.project_name, record.short_index, "facebook"))
    with pytest.raises(FacebookPermanentError):
        adapter.publish(
            record,
            conn=queue_conn,
            delivery_id=delivery_id,
            video_bytes=b"x",
            video_state=video_state,
            scheduled_publish_time=scheduled,
        )
    session.post.assert_not_called()
    session.get.assert_not_called()
    assert (
        dict(find_delivery(queue_conn, record.project_name, record.short_index, "facebook"))
        == before
    )


@pytest.mark.parametrize("state", ["DRAFT", "PUBLISHED"])
def test_low_level_refuses_time_on_non_scheduled_finish(state):
    session = Mock()
    with pytest.raises(FacebookPermanentError):
        FacebookReelsAdapter(CREDS, session=session).finish_upload(
            HANDLE,
            FacebookPayload(description="x"),
            state,
            datetime.now(timezone.utc) + timedelta(hours=2),
        )
    session.post.assert_not_called()


# --- Read-back after finish ---------------------------------------------

#: The reel was found but is still processing or failed: neither is live.
PROCESSING_BODY = {"status": {"video_status": "processing", "processing_phase": {"status": "in_progress"}, "publishing_phase": {"status": "not_started"}}}  # fmt: skip
FAILED_BODY = {"status": {"video_status": "error", "processing_phase": {"status": "error"}, "publishing_phase": {"status": "not_started"}}}  # fmt: skip


def _finish_ok_session(*reads):
    return Mock(
        post=Mock(
            side_effect=[
                _resp(200, {"video_id": "v-1", "upload_url": "https://rupload.facebook.com/x"}),
                _resp(200, {}),
                _resp(200, {"success": True, "post_id": "p-1"}),
            ]
        ),
        get=Mock(side_effect=list(reads)),
    )


@pytest.mark.parametrize(
    "read_back",
    [
        _resp(200, PROCESSING_BODY),
        _resp(200, FAILED_BODY),
        # Graph's answer for an id it does not know (not found).
        _resp(400, {"error": {"code": 100, "message": "Unsupported get request"}}),
    ],
)
def test_finish_success_is_not_a_published_receipt_until_the_reel_reads_back_live(
    queue_conn, read_back
):
    """Finish returning ``success`` is Facebook accepting the request. Before,
    the row was marked published right there, so a reel that failed
    processing or never appeared still read as posted. Now it stays the
    unknown outcome, with its id kept, for the reconcile pass."""
    session = _finish_ok_session(read_back)
    adapter = FacebookShortsAdapter(FacebookReelsAdapter(CREDS, session=session))
    record = _record()
    delivery_id = enqueue(queue_conn, record.project_name, record.short_index, "facebook", "h1")

    with pytest.raises(FacebookFinishUnknownError, match="does not read back published"):
        adapter.publish(record, conn=queue_conn, delivery_id=delivery_id, video_bytes=b"x")

    row = find_delivery(queue_conn, record.project_name, record.short_index, "facebook")
    assert row["status"] == "awaiting_facebook_reconcile"
    assert row["platform_upload_id"] == "v-1"
    assert row["platform_post_id"] is None and row["published_at"] is None


@pytest.fixture(autouse=True)
def no_readback_wait(monkeypatch):
    waits = []
    monkeypatch.setattr("gomoveshift.publishing.facebook_adapter._sleep", waits.append)
    return waits


def test_a_reel_still_processing_is_published_by_the_next_read(queue_conn):
    still = [_resp(200, PROCESSING_BODY)] * READBACK_TRIES
    session = _finish_ok_session(*still, _resp(200, LIVE_STATUS_BODY))
    adapter = FacebookShortsAdapter(FacebookReelsAdapter(CREDS, session=session))
    record = _record()
    delivery_id = enqueue(queue_conn, record.project_name, record.short_index, "facebook", "h1")
    with pytest.raises(FacebookFinishUnknownError):
        adapter.publish(record, conn=queue_conn, delivery_id=delivery_id, video_bytes=b"x")

    adapter.publish(record, conn=queue_conn, delivery_id=delivery_id, video_bytes=b"x")

    row = find_delivery(queue_conn, record.project_name, record.short_index, "facebook")
    assert row["status"] == "published" and row["platform_post_id"] == "v-1"
    assert row["published_at_source"] == PLATFORM  # confirmed by the read, not the finish
    assert session.post.call_count == 3  # never a second start or finish


# --- Byte upload: a long send bound, and resume from what Facebook holds (#758) ---

RUPLOAD_URL = "https://rupload.facebook.com/video-upload/v21.0/1234567890"
WRITE_TIMEOUT = requests.exceptions.ConnectionError(
    "('Connection aborted.', TimeoutError('The write operation timed out'))"
)


def _uploading(bytes_transferred, status="in_progress"):
    return _resp(
        200,
        {"status": {"uploading_phase": {"status": status, "bytes_transferred": bytes_transferred}}},
    )


def _sent(call):
    _, kwargs = call
    return kwargs["headers"], kwargs["data"].read(), kwargs["timeout"]


def test_byte_upload_gives_each_sent_block_a_long_bound():
    # 2 Dec 2026, Day 17 reel (323 MB): three drains failed "The write
    # operation timed out" because each 16 KB block had only the 10 s
    # connect bound of GRAPH_TIMEOUT while the body was sent.
    session = Mock(post=Mock(return_value=_resp(200, {"success": True})))
    FacebookReelsAdapter(CREDS, session=session).upload_video(RUPLOAD_URL, b"bytes")
    headers, data, timeout = _sent(session.post.call_args)
    assert timeout[0] >= 60
    assert headers["offset"] == "0" and headers["file_size"] == "5" and data == b"bytes"


def test_a_broken_off_upload_resumes_from_the_bytes_facebook_holds():
    session = Mock(
        post=Mock(side_effect=[WRITE_TIMEOUT, _resp(200, {"success": True})]),
        get=Mock(return_value=_uploading(3)),
    )
    FacebookReelsAdapter(CREDS, session=session).upload_video(RUPLOAD_URL, b"abcdefgh")
    first, second = session.post.call_args_list
    assert _sent(first)[0]["offset"] == "0"
    headers, data, _ = _sent(second)
    assert headers["offset"] == "3" and headers["file_size"] == "8" and data == b"defgh"
    assert session.get.call_args.args[0].endswith("/1234567890")


def test_an_upload_facebook_already_holds_whole_is_not_sent_again():
    session = Mock(
        post=Mock(side_effect=[WRITE_TIMEOUT]),
        get=Mock(return_value=_uploading(8, status="complete")),
    )
    FacebookReelsAdapter(CREDS, session=session).upload_video(RUPLOAD_URL, b"abcdefgh")
    assert session.post.call_count == 1


def test_a_resume_that_makes_no_progress_gives_up_with_the_send_error():
    session = Mock(
        post=Mock(side_effect=[WRITE_TIMEOUT] * 10),
        get=Mock(return_value=_uploading(3)),
    )
    adapter = FacebookReelsAdapter(CREDS, session=session)
    with pytest.raises(type(WRITE_TIMEOUT)):
        adapter.upload_video(RUPLOAD_URL, b"abcdefgh")
    assert session.post.call_count == 2  # the first send, one resume, then no progress


def test_resumes_stop_after_a_bounded_number_of_tries():
    progress = iter(range(1, 100))
    session = Mock(
        post=Mock(side_effect=lambda *a, **k: (_ for _ in ()).throw(WRITE_TIMEOUT)),
        get=Mock(side_effect=lambda *a, **k: _uploading(next(progress))),
    )
    adapter = FacebookReelsAdapter(CREDS, session=session)
    with pytest.raises(type(WRITE_TIMEOUT)):
        adapter.upload_video(RUPLOAD_URL, b"x" * 1000)
    assert 2 <= session.post.call_count <= 8


def test_an_unreadable_upload_status_raises_the_send_error():
    session = Mock(
        post=Mock(side_effect=[WRITE_TIMEOUT]),
        get=Mock(return_value=_resp(500, {"error": {"code": 2, "message": "down"}})),
    )
    with pytest.raises(type(WRITE_TIMEOUT)):
        FacebookReelsAdapter(CREDS, session=session).upload_video(RUPLOAD_URL, b"abcdefgh")
    assert session.post.call_count == 1


@pytest.mark.parametrize("held", [-1, 9, "3", None])
def test_an_impossible_held_byte_count_is_never_resumed_from(held):
    session = Mock(post=Mock(side_effect=[WRITE_TIMEOUT]), get=Mock(return_value=_uploading(held)))
    with pytest.raises(type(WRITE_TIMEOUT)):
        FacebookReelsAdapter(CREDS, session=session).upload_video(RUPLOAD_URL, b"abcdefgh")
    assert session.post.call_count == 1


def test_an_upload_url_without_a_video_id_is_not_resumed():
    session = Mock(post=Mock(side_effect=[WRITE_TIMEOUT]), get=Mock())
    with pytest.raises(type(WRITE_TIMEOUT)):
        FacebookReelsAdapter(CREDS, session=session).upload_video(
            "https://rupload.facebook.com/x", b"abcdefgh"
        )
    session.get.assert_not_called()


# --- Read-back: a reel still processing is read again before the hour's wait ---


def _publish_once(queue_conn, session):
    adapter = FacebookShortsAdapter(FacebookReelsAdapter(CREDS, session=session))
    record = _record()
    delivery_id = enqueue(queue_conn, record.project_name, record.short_index, "facebook", "h1")
    adapter.publish(record, conn=queue_conn, delivery_id=delivery_id, video_bytes=b"x")
    return find_delivery(queue_conn, record.project_name, record.short_index, "facebook")


def test_a_reel_still_processing_after_finish_is_published_in_the_same_drain(
    queue_conn, no_readback_wait
):
    # 27 Nov - 2 Dec 2026: seven reels (rows 286-397) read "processing" right
    # after finish and so waited a whole hourly drain to be marked published,
    # with their first comment held back that long.
    session = _finish_ok_session(
        _resp(200, PROCESSING_BODY), _resp(200, PROCESSING_BODY), _resp(200, LIVE_STATUS_BODY)
    )
    row = _publish_once(queue_conn, session)
    assert row["status"] == "published" and row["platform_post_id"] == "v-1"
    assert no_readback_wait == [READBACK_WAIT_S, READBACK_WAIT_S]
    assert session.post.call_count == 3


def test_read_back_stops_after_a_bounded_number_of_reads(queue_conn, no_readback_wait):
    session = _finish_ok_session(*[_resp(200, PROCESSING_BODY)] * (READBACK_TRIES + 3))
    with pytest.raises(FacebookFinishUnknownError, match="does not read back published"):
        _publish_once(queue_conn, session)
    assert session.get.call_count == READBACK_TRIES
    assert READBACK_TRIES * READBACK_WAIT_S <= 180  # a drain is never held for long


@pytest.mark.parametrize(
    "read_back",
    [
        _resp(200, FAILED_BODY),
        _resp(400, {"error": {"code": 100, "message": "Unsupported get request"}}),
    ],
)
def test_a_failed_or_missing_reel_is_not_read_again(queue_conn, no_readback_wait, read_back):
    session = _finish_ok_session(read_back, _resp(200, LIVE_STATUS_BODY))
    with pytest.raises(FacebookFinishUnknownError):
        _publish_once(queue_conn, session)
    assert session.get.call_count == 1 and no_readback_wait == []
