"""The proof receipt's platform readers and its overlay check
(``publishing/post_receipt_readers.py``). Each reader is given the body a Graph or Data
API call would return; nothing here reaches Facebook, Instagram or YouTube."""

from __future__ import annotations

import dataclasses
import hashlib
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from gomoveshift.publishing import post_receipt as pr
from gomoveshift.publishing import post_receipt_readers as prr
from gomoveshift.publishing.post_receipt_check import build_receipt

from post_receipt_fakes import (
    NOW,
    PROJECT,
    FakeReader,
    all_stories,
    queue_conn,
    readers,
    row_of,
    seed_item,
)


@pytest.fixture
def conn(tmp_path):
    yield from queue_conn(tmp_path)


WHEN = "2026-01-02T03:04:05+0000"


def _graph_reader(make, body):
    reader = object.__new__(make())
    reader._base, reader._page_id, reader._ig_user_id = "https://graph.invalid/v1", "page", "ig"
    reader._access_token = "not-a-token"  # noqa: S105 -- a fake, never sent
    reader.asked = []

    def get(url, **kwargs):
        reader.asked.append((url, kwargs.get("params", {}).get("fields")))
        return body

    reader._get = get
    return reader


# --- Facebook -------------------------------------------------------------------------------


def test_facebook_reel_read_back():
    body = {
        "id": "v1",
        "permalink_url": "/reel/v1",
        "description": "words",
        "created_time": "2026-01-02T03:00:00+0000",
        "status": {"publishing_phase": {"publish_status": "published", "publish_time": WHEN}},
        "source": "https://video.invalid/v1.mp4",
    }
    post = _graph_reader(prr._make_facebook_reader, body).read_post("v1")
    assert post.live is True and post.caption == "words"
    assert post.link.startswith("https://") and post.link.endswith("/reel/v1")
    assert post.posted_at == pr._utc(WHEN)
    assert post.posted_at_field == "status.publishing_phase.publish_time"
    assert post.media_url == "https://video.invalid/v1.mp4"


def test_facebook_post_time_is_created_time_when_graph_gives_no_publish_time():
    body = {"id": "v1", "created_time": WHEN, "status": {"publishing_phase": {}}}
    post = _graph_reader(prr._make_facebook_reader, body).read_post("v1")
    assert (post.posted_at, post.posted_at_field) == (pr._utc(WHEN), "created_time")
    assert post.live is False and post.detail == "not published"


def test_facebook_photo_read_back():
    body = {
        "id": "p1",
        "permalink_url": "https://facebook.invalid/p1",
        "message": "photo words",
        "created_time": WHEN,
        "is_published": True,
        "full_picture": "http://not-https.invalid/p.jpg",
    }
    reader = _graph_reader(prr._make_facebook_reader, body)
    post = reader.read_post("p1", kind="photo")
    assert post.live is True and post.caption == "photo words"
    assert post.media_url is None  # only an https address is ever downloaded
    assert "is_published" in reader.asked[0][1]


def test_facebook_answers_no_post():
    with pytest.raises(pr.ReadBackError):
        _graph_reader(prr._make_facebook_reader, {}).read_post("gone")


# --- Instagram ------------------------------------------------------------------------------


def test_instagram_read_back_takes_a_carousels_first_child():
    body = {
        "id": "m1",
        "permalink": "https://instagram.invalid/p/m1",
        "caption": "ig words",
        "timestamp": WHEN,
        "children": {"data": [{"media_type": "IMAGE", "media_url": "https://cdn.invalid/1.jpg"}]},
    }
    post = _graph_reader(prr._make_instagram_reader, body).read_post("m1", kind="photo")
    assert post.live is True and post.link == "https://instagram.invalid/p/m1"
    assert (post.posted_at, post.posted_at_field) == (pr._utc(WHEN), "timestamp")
    assert post.media_url == "https://cdn.invalid/1.jpg"


def test_instagram_media_with_no_permalink_is_not_live():
    post = _graph_reader(prr._make_instagram_reader, {"id": "m1"}).read_post("m1")
    assert post.live is False and post.link is None


# --- YouTube --------------------------------------------------------------------------------


def _youtube(items):
    request = SimpleNamespace(execute=lambda: {"items": items})
    videos = SimpleNamespace(list=lambda **kw: request)
    return prr.YouTubeReader(SimpleNamespace(videos=lambda: videos))


def test_a_public_youtube_video_reads_back_its_link_and_publish_time():
    item = {
        "id": "yt1",
        "snippet": {"title": "T", "description": "D", "publishedAt": "2026-01-02T03:04:05Z"},
        "status": {"privacyStatus": "public"},
    }
    post = _youtube([item]).read_post("yt1")
    assert post.live is True and post.link == "https://youtu.be/yt1"
    assert post.posted_at == pr._utc("2026-01-02T03:04:05+00:00")
    assert (post.title, post.caption) == ("T", "D")


def test_a_private_youtube_video_is_not_live_and_its_upload_time_is_not_a_post_time():
    item = {
        "id": "yt1",
        "snippet": {"publishedAt": "2026-01-02T03:04:05Z"},
        "status": {"privacyStatus": "private"},
    }
    post = _youtube([item]).read_post("yt1")
    assert post.live is False and post.link is None and post.posted_at is None
    assert post.detail == "privacyStatus private"


def test_youtube_returning_no_video_is_a_failed_read():
    with pytest.raises(pr.ReadBackError):
        _youtube([]).read_post("yt1")


# --- credentials ----------------------------------------------------------------------------


def test_no_credentials_folder_gives_readers_that_say_so():
    built = prr.build_readers(SimpleNamespace(seo=SimpleNamespace()))
    assert set(built) == {"facebook", "instagram", "youtube"}
    with pytest.raises(pr.ReadBackError, match="credentials could not be loaded"):
        built["instagram"].read_post("m1")


def test_a_refused_token_at_load_is_said_as_refused():
    reader = prr._Unavailable("youtube", RuntimeError("invalid_grant"), refused=True)
    with pytest.raises(pr.ReadBackError) as caught:
        reader.read_stories()
    assert caught.value.queue_state == "auth_blocked"


def test_a_download_stops_at_the_size_cap(monkeypatch):
    monkeypatch.setattr(prr, "MAX_MEDIA_BYTES", 10)
    response = SimpleNamespace(
        status_code=200,
        iter_content=lambda chunk_size: iter([b"x" * 6, b"x" * 6]),
        close=lambda: None,
    )
    session = SimpleNamespace(get=lambda url, **kw: response)
    with pytest.raises(pr.ReadBackError, match="larger than 10 bytes"):
        prr._download(session, "https://cdn.invalid/big.mp4")


# --- the overlay check, drawn for real ------------------------------------------------------


def tiny_reel(path):
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 5, (72, 128))
    for n in range(25):  # five seconds: the frame at 3 s exists
        writer.write(np.full((128, 72, 3), (n * 10) % 255, dtype=np.uint8))
    writer.release()
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _receipt(conn, tmp_path, rdrs):
    return build_receipt(
        conn, PROJECT, 0, readers=rdrs, now=NOW, story_needed_for=all_stories,
        visual=prr.draw_visual, visual_path=tmp_path / "proof.png", sleep=lambda s: None,
    )  # fmt: skip


def test_the_overlay_check_is_drawn_from_the_served_file_or_the_matching_render(conn, tmp_path):
    seed_item(conn, tmp_path, sha=tiny_reel(tmp_path / "reel.mp4"))
    rdrs = readers()

    def read_post(post_id, *, kind="video", reader=rdrs["instagram"]):
        post = FakeReader.read_post(reader, post_id, kind=kind)
        return dataclasses.replace(post, media_url="https://cdn.invalid/ig.mp4")

    rdrs["instagram"].read_post = read_post
    rdrs["instagram"].fetch_media = lambda url: (tmp_path / "reel.mp4").read_bytes()
    rdrs["facebook"].fetch_media = lambda url: pytest.fail("Facebook served no file")
    receipt = _receipt(conn, tmp_path, rdrs)

    visual = receipt["visual"]
    assert receipt["verdict"] == "green", receipt["red"]
    assert visual["ok"] is True
    assert visual["label"] == "overlay check, not a platform screenshot"
    assert Path(visual["path"]).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert visual["frames"]["instagram"]["source"].startswith("the file instagram serves")
    # Meta serves no video file with licensed audio: the matching render stands in.
    assert "served no media address" in visual["frames"]["facebook"]["source"]
    assert "YouTube serves no file" in visual["frames"]["youtube"]["source"]
    assert visual["safe_zone"]["bottom"] == prr.REEL_BOTTOM_SAFE
    assert visual["frame_at_s"] == prr.FRAME_AT_S


def test_a_render_that_is_not_the_uploaded_one_gives_no_frame(conn, tmp_path):
    tiny_reel(tmp_path / "reel.mp4")
    seed_item(conn, tmp_path, sha="b" * 64)
    receipt = _receipt(conn, tmp_path, readers())
    assert receipt["verdict"] == "red"
    assert "sha256 differs" in receipt["visual"]["frames"]["youtube"]["error"]
    assert receipt["red"][0]["cause"] == "visual"


def test_a_refused_token_on_the_media_read_is_said_as_such(conn, tmp_path):
    class RefusedError(RuntimeError):
        queue_state = "auth_blocked"

    seed_item(conn, tmp_path)
    reader = readers(instagram={"fail": 1, "error": RefusedError("token")})["instagram"]
    frame = prr.platform_frame(conn, row_of(conn, "instagram"), reader, kind="day_reel")
    assert frame.ok is False and frame.error.startswith("access token refused")


def test_the_frame_is_taken_three_seconds_in(tmp_path):
    tiny_reel(tmp_path / "reel.mp4")
    frame = prr.frame_from_video_file(tmp_path / "reel.mp4")
    assert frame is not None and abs(int(frame[0, 0, 0]) - 150) <= 12  # frame 15 of 25


def test_a_photo_post_panel_has_no_reel_overlay(conn, tmp_path):
    seed_item(conn, tmp_path, project="photo-day-4", platforms=("facebook",))
    conn.execute("UPDATE deliveries SET upload_kind='facebook_page_photo'")
    conn.commit()
    _, png = cv2.imencode(".png", np.full((40, 30, 3), 200, dtype=np.uint8))
    rdrs = readers()
    rdrs["facebook"].read_post = lambda pid, kind="video": dataclasses.replace(
        FakeReader.read_post(rdrs["facebook"], pid, kind=kind),
        media_url="https://cdn.invalid/p.jpg",
    )
    rdrs["facebook"].fetch_media = lambda url: png.tobytes()
    receipt = build_receipt(
        conn, "photo-day-4", 0, readers=rdrs, now=NOW + timedelta(hours=1),
        visual=prr.draw_visual, visual_path=tmp_path / "photo.png", sleep=lambda s: None,
    )  # fmt: skip
    assert receipt["visual"]["ok"] is True
    assert receipt["visual"]["safe_zone"] is None and receipt["visual"]["frame_at_s"] is None
