"""The rehearsal's walls and fakes: the live queue is refused, nothing leaves the copy,
and the fakes record what each platform would have received."""

from __future__ import annotations

import socket
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gomoveshift.config import Config
from gomoveshift.publishing.rehearsal import fakes
from gomoveshift.publishing.rehearsal.sandbox import (
    LiveRefusedError,
    OutboundRefusedError,
    Sandbox,
    WriteRefusedError,
    queue_dir,
    refuse_live,
)

START = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)


def _config(tmp_path: Path) -> Config:
    cfg = Config()
    cfg.seo.storage_path = str(tmp_path / "live-queue")
    return cfg


def test_the_live_queue_or_a_root_holding_it_is_refused(tmp_path):
    cfg = _config(tmp_path)
    with pytest.raises(LiveRefusedError):
        refuse_live(tmp_path / "live-queue", cfg)
    with pytest.raises(LiveRefusedError):
        refuse_live(tmp_path, cfg)  # holds the live queue
    copy = tmp_path / "copy"
    assert refuse_live(copy, cfg) == copy.resolve()


def test_a_copy_whose_queue_links_to_the_live_one_is_refused(tmp_path):
    cfg = _config(tmp_path)
    live = Path(cfg.seo.storage_path)
    live.mkdir()
    (live / "social_queue.sqlite3").write_bytes(b"")
    copy = tmp_path / "copy"
    queue_dir(copy).mkdir(parents=True)
    (queue_dir(copy) / "social_queue.sqlite3").symlink_to(live / "social_queue.sqlite3")
    with pytest.raises(LiveRefusedError):
        refuse_live(copy, cfg)


def test_inside_the_sandbox_nothing_leaves_the_copy(tmp_path):
    copy = tmp_path / "copy"
    copy.mkdir()
    outside = Path.home() / ".gms-rehearsal-must-not-exist"
    with Sandbox(copy, _config(tmp_path), start=START) as box:
        with pytest.raises(WriteRefusedError):
            outside.write_text("no")
        (copy / "inside.txt").write_text("yes")
        with pytest.raises((OutboundRefusedError, OSError)):
            socket.create_connection(("example.com", 443), timeout=1)
        with pytest.raises((OutboundRefusedError, OSError)):
            urllib.request.urlopen("https://example.com/")  # noqa: S310 -- refused by design
        assert box.now() >= START
        box.at(START + timedelta(hours=3))
        assert box.now() >= START + timedelta(hours=3)
    assert not outside.exists()
    assert (copy / "inside.txt").read_text() == "yes"
    assert box.refused_writes and box.blocked


def test_the_fake_graph_records_a_reel_and_injects_a_fault():
    rec = fakes.Recorder()
    graph = fakes.FakeGraph(rec)
    rec.faults.append(fakes.Fault("instagram.container", (400, {"error": {"code": 4}}), 1))
    base = f"https://{fakes.GRAPH_HOST}/v21.0/{fakes.FAKE_IG_USER_ID}"
    failed = graph.request("post", f"{base}/media", data={"media_type": "REELS", "caption": "x"})
    assert failed.status_code == 400 and rec.faults[0].hits == 1
    made = graph.request(
        "post", f"{base}/media", data={"media_type": "REELS", "caption": "x"}
    ).json()
    graph.request("post", made["uri"], data=b"video bytes")
    out = graph.request("post", f"{base}/media_publish", data={"creation_id": made["id"]}).json()
    [sent] = rec.sent
    assert sent.platform == "instagram" and sent.surface == "reel" and sent.target == out["id"]
    assert sent.media_sha256 == fakes.sha256_of(b"video bytes") and sent.caption == "x"


def test_the_fake_site_answers_like_the_live_one():
    rec = fakes.Recorder()
    site = fakes.FakeSite(rec, '{"trips": []}', {"trip-a": ["3"]})
    assert (
        site.answer("GET", "https://x/journal-trips.json", {"User-Agent": "Python-urllib/3"})[0]
        == 403
    )
    assert site.answer("GET", "https://x/journal-trips.json", {"User-Agent": "gms"}) == (
        200,
        b'{"trips": []}',
    )
    site.status = 403
    assert site.answer("GET", "https://x/journal-trips.json", {"User-Agent": "gms"})[0] == 403
