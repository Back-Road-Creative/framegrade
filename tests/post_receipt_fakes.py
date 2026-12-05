"""Fakes for the proof-receipt tests (``publishing/post_receipt*.py``): one posted
item in a real queue database, and readers that answer what a platform's API would.
Nothing here reaches Facebook, Instagram or YouTube."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from gomoveshift.pipeline.drive_phases.phase_d import _serialize_publish_plan
from gomoveshift.publishing import post_receipt as pr
from gomoveshift.publishing.models import (
    FacebookPayload,
    InstagramPayload,
    MediaFingerprint,
    PlatformPayloads,
    PublishPlan,
    RouteSelection,
    ScheduleWindow,
    ShortPublishRecord,
    YouTubePayload,
)
from gomoveshift.publishing.queue import (
    PUBLISHED_AT_PLATFORM_CONFIRMED,
    enqueue,
    open_queue_db,
    transition,
)

NOW = datetime.now(timezone.utc).replace(microsecond=0)
SLOT = NOW - timedelta(hours=3)
DAY_LINK = "https://journal.invalid/journeys/some-trip/#day-4"
PROJECT = "day-reel-abc123"
CAPTIONS = {
    "facebook": f"Day 4 on the road. {DAY_LINK}",
    "instagram": "Day 4 on the road. Full story at the link in our bio.",
    "youtube": f"Day 4 on the road.\n{DAY_LINK}",
}
TITLE = "Day 4 on the road"
COMMENTS = {"facebook": f"Day 4 in full: {DAY_LINK}", "youtube": f"Day 4 in full: {DAY_LINK}"}
POST_IDS = {"facebook": "fb-video-1", "instagram": "ig-media-1", "youtube": "yt-video-1"}


def _record(tmp_path, project=PROJECT, short_index=0, sampled_regions=(), sha="a" * 64):
    return ShortPublishRecord(
        project_name=project,
        lf_index=0,
        short_index=short_index,
        media=MediaFingerprint(str(tmp_path / "reel.mp4"), 1, 20.0, 1080, 1920, "h264", sha),
        schedule=ScheduleWindow(SLOT, "UTC"),
        recording_date=SLOT.date().isoformat(),
        sampled_regions=sampled_regions,
        parent_lf_video_id="vid",
        parent_lf_publish_at=SLOT,
        payloads=PlatformPayloads(
            youtube=YouTubePayload(TITLE, CAPTIONS["youtube"]),
            instagram=InstagramPayload(CAPTIONS["instagram"]),
            facebook=FacebookPayload(CAPTIONS["facebook"]),
        ),
        consent_hash="c",
        reviewed_plan_hash="HASH1",
        routes=RouteSelection(selected=("youtube", "instagram", "facebook")),
    )


def seed_item(
    conn, tmp_path, *, project=PROJECT, published_at=None, platforms=pr.PLATFORMS, sha="a" * 64
):
    """One item posted on ``platforms``: rows published ``published_at`` (default a
    minute after the slot, so the stories have settled), each with its post id, slot
    and first comment, and their sidecar."""
    sidecar = tmp_path / f"{project}_publish_plan.json"
    sidecar.write_text(
        _serialize_publish_plan(PublishPlan(shorts=(_record(tmp_path, project, sha=sha),))),
        encoding="utf-8",
    )
    published_at = published_at or (SLOT + timedelta(minutes=1))
    ids = {}
    for platform in platforms:
        did = enqueue(
            conn, project, 0, platform, "HASH1", sidecar_path=str(sidecar),
            scheduled_at=SLOT.isoformat(), first_comment_text=COMMENTS.get(platform),
        )  # fmt: skip
        fields = {"platform_post_id": POST_IDS[platform]}
        if platform == "youtube":
            fields = {"platform_upload_id": POST_IDS[platform], "platform_post_id": "playlist"}
        assert transition(
            conn, did, "queued", "published", published_at_source=PUBLISHED_AT_PLATFORM_CONFIRMED,
            **fields,
        )  # fmt: skip
        conn.execute(
            "UPDATE deliveries SET published_at=?, first_comment_posted_at=? WHERE id=?",
            (
                published_at.isoformat(),
                published_at.isoformat() if platform in COMMENTS else None,
                did,
            ),
        )
        ids[platform] = did
    conn.commit()
    return ids


class FakeReader:
    """What a platform's API would answer, set per test. ``fail`` reads raise first."""

    def __init__(self, platform, **over):
        self.platform = platform
        self.link = over.get("link", f"https://{platform}.invalid/p/{POST_IDS[platform]}")
        self.live = over.get("live", True)
        self.posted_at = over.get("posted_at", SLOT + timedelta(minutes=1))
        self.caption = over.get("caption", CAPTIONS[platform])
        self.title = over.get("title", TITLE if platform == "youtube" else None)
        self.comment = over.get("comment", True)
        self.stories = over.get(
            "stories", [{"id": "story-1", "created": SLOT + timedelta(minutes=2), "media_id": ""}]
        )
        self.fail = over.get("fail", 0)
        self.error = over.get("error", RuntimeError("graph answered 500"))
        self.calls = []

    def read_post(self, post_id, *, kind="video"):
        self.calls.append(("read_post", post_id, kind))
        if self.fail:
            self.fail -= 1
            raise self.error
        return pr.LivePost(
            link=self.link, live=self.live, posted_at=self.posted_at,
            posted_at_field="fake", caption=self.caption, title=self.title,
        )  # fmt: skip

    def first_comment_present(self, post_id, text, *, kind="video"):
        self.calls.append(("comment", post_id, text))
        return self.comment

    def read_stories(self):
        self.calls.append(("stories",))
        return list(self.stories)


def readers(**over):
    return {p: FakeReader(p, **over.get(p, {})) for p in pr.PLATFORMS}


def all_stories(project, kind):
    return {"facebook": True, "instagram": True}


def fake_visual(conn, receipt, rows, *, readers, out_path, kind):
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_bytes(b"png")
    return {"ok": True, "label": pr.VISUAL_LABEL, "path": str(out_path), "frames": {}}


def queue_conn(tmp_path):
    """The queue database under ``tmp_path / "seo"``, closed after the test (each test
    module's ``conn`` fixture yields from it)."""
    c = open_queue_db(tmp_path / "seo")
    try:
        yield c
    finally:
        c.close()


def mark_story(conn, project, surface, post_id, state="live"):
    """A story mark in ``meta_surfaces``' ledger, as its own pass leaves it."""
    from gomoveshift.publishing import meta_surfaces

    meta_surfaces.init_ledger(conn)
    conn.execute(
        "INSERT INTO meta_surface_posts (content_key, surface, state, post_id, noted_at) "
        "VALUES (?,?,?,?,?)",
        (project, surface, state, post_id, NOW.isoformat()),
    )
    conn.commit()


def row_of(conn, platform):
    return dict(conn.execute("SELECT * FROM deliveries WHERE platform=?", (platform,)).fetchone())
