"""Meta's HTTP status and error code reach the raised error and the delivery record.

Before: the Facebook photo and Instagram clients turned every Graph refusal into a bare
"unconfirmed" error, so a 400 code 368 (spam block), a 500 outage and a 190 token refusal all
read the same in ``deliveries.error_detail``. Now the two integers ride on the error
(``http_status`` / ``meta_code``) and at the end of its message -- and still nothing else from
the response: no platform message, request, token or caption.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from gomoveshift.publishing.dispatch import drain_queue
from gomoveshift.publishing.facebook_photo_client import (
    FacebookPagePhotoClient,
    PhotoUploadAuthBlockedError,
    PhotoUploadUnknownError,
)
from gomoveshift.publishing.facebook_photo_delivery import (
    AuthorizedPhoto,
    FacebookPhotoDelivery,
    PhotoDeliveryPendingError,
)
from gomoveshift.publishing.handlers import make_facebook_page_photo_handler
from gomoveshift.publishing.instagram_photo_client import (
    InstagramContainerError,
    InstagramPhotoClient,
    InstagramPublishUnknownError,
)
from gomoveshift.publishing.queue import enqueue, is_auth_blocked, open_queue_db

TOKEN = "test-private-token-never-in-errors"  # noqa: S105 -- synthetic sentinel
GRAPH_MESSAGE = "Graph's own words, never copied"
JPEG = b"\xff\xd8\xffstatus-test\xff\xd9"
SHA = hashlib.sha256(JPEG).hexdigest()
NOW = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)


class Response:
    def __init__(self, body, status):
        self.body, self.status_code = body, status
        self.headers = {"facebook-api-version": "v21.0"}

    def json(self):
        return self.body


class Session:
    def __init__(self, *responses):
        self.responses = list(responses)

    def mount(self, *_):
        pass

    def request(self, method, url, **kwargs):
        return self.responses.pop(0)


def _graph_error(status, code, subcode=None):
    error = {"message": GRAPH_MESSAGE, "code": code, "fbtrace_id": TOKEN}
    if subcode is not None:
        error["error_subcode"] = subcode
    return Response({"error": error}, status)


def _fb(*responses):
    return FacebookPagePhotoClient(
        {"page_id": "123", "page_access_token": TOKEN}, session=Session(*responses)
    )


def _clean(text):
    assert TOKEN not in text and GRAPH_MESSAGE not in text, text


def test_a_facebook_photo_refusal_carries_metas_status_and_code():
    with pytest.raises(PhotoUploadUnknownError) as caught:
        _fb(_graph_error(400, 368)).upload_photo(
            JPEG, caption="c", expected_sha256=SHA, published=True
        )
    exc = caught.value
    assert (exc.http_status, exc.meta_code) == (400, 368)
    assert "HTTP 400" in str(exc) and "Meta error code 368" in str(exc)
    _clean(str(exc))


def test_a_refused_token_still_pauses_and_now_says_why():
    with pytest.raises(PhotoUploadAuthBlockedError) as caught:
        _fb(_graph_error(401, 190, 463)).upload_photo(
            JPEG, caption="c", expected_sha256=SHA, published=True
        )
    exc = caught.value
    assert is_auth_blocked(exc), "the auth pause reads it exactly as before"
    assert (exc.http_status, exc.meta_code, exc.meta_subcode) == (401, 190, 463)
    _clean(str(exc))


def test_instagram_refusals_carry_metas_status_and_code():
    ig = InstagramPhotoClient(
        {"ig_user_id": "77", "page_access_token": TOKEN},
        session=Session(_graph_error(400, 9004), _graph_error(500, 2)),
    )
    with pytest.raises(InstagramContainerError) as container:
        ig.create_photo_container("https://example.invalid/a.jpg", "caption")
    assert (container.value.http_status, container.value.meta_code) == (400, 9004)
    with pytest.raises(InstagramPublishUnknownError) as publish:
        ig.publish("555")
    assert (publish.value.http_status, publish.value.meta_code) == (500, 2)
    assert "HTTP 500" in str(publish.value)
    _clean(str(container.value) + str(publish.value))


def _delivery(db, identifier, client):
    approval = AuthorizedPhoto(
        delivery_id=identifier, queue_plan_hash="queue-plan", plan_sha256="a" * 64,
        receipt_sha256="b" * 64, nonce="c" * 64, item_index=0, page_id="123", caption="c",
        media_sha256=SHA, jpeg_bytes=JPEG, valid_until=NOW + timedelta(minutes=5),
        published=True, kind="PHOTO", timing="immediate", audience="public",
        media_purpose="publication_master",
    )  # fmt: skip
    return FacebookPhotoDelivery(
        db, client, authorize=Mock(return_value=approval), worker_id="w", clock=lambda: NOW
    )


def test_the_delivery_error_and_its_record_carry_metas_status_and_code(tmp_path):
    db = open_queue_db(tmp_path)
    identifier = enqueue(db, "job42", 0, "facebook", "queue-plan")
    delivery = _delivery(db, identifier, _fb(_graph_error(400, 368)))
    row = dict(db.execute("SELECT * FROM deliveries WHERE id=?", (identifier,)).fetchone())
    with pytest.raises(PhotoDeliveryPendingError) as caught:
        delivery.deliver(row)
    assert (caught.value.http_status, caught.value.meta_code) == (400, 368)
    assert "HTTP 400, Meta error code 368" in str(caught.value)

    # The drain records the delivery error's text as the row's error_detail.
    db2 = open_queue_db(tmp_path / "second")
    second = enqueue(db2, "job43", 0, "facebook", "queue-plan")
    handler = make_facebook_page_photo_handler(_delivery(db2, second, _fb(_graph_error(400, 368))))
    result = drain_queue(db2, {"facebook": handler}, owner="w", now=NOW.isoformat())
    assert result.attempted == 1, result
    detail = db2.execute("SELECT error_detail FROM deliveries WHERE id=?", (second,)).fetchone()[0]
    assert detail and "HTTP 400, Meta error code 368" in detail, detail
    _clean(detail)
