"""Exactly one story per platform per approved photo: the mechanical gate.

Owner, 2026-12-05: every post reaches the Facebook and the Instagram story, and
never twice. A story of an approved photo is keyed on that photo's sha256: it
claims ``(sha256, surface)`` (a primary key) together with its reservation,
before any request; another content holding the claim, pending, unknown or
live, refuses it. These tests run Picker photos through the delivery's story
step and the recurring story pass against a fake Meta that keeps every story it
was made to create, and fail on a missing story or on two stories of one photo,
on either platform: reruns, a second pass, a crash after the claim, an answer
lost after Meta made the story, and the same photo arriving as two jobs.
"""

from __future__ import annotations

import hashlib
import itertools
from datetime import datetime, timedelta, timezone

import pytest
import requests

from gomoveshift.publishing import meta_surfaces as ms
from gomoveshift.publishing.queue import open_queue_db

PLATFORMS = ("facebook", "instagram")
START = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
IDS = itertools.count(5000)


class Meta:
    """Both platforms' stories as Meta keeps them, each with the photo it shows."""

    def __init__(self):
        self.stories = {p: [] for p in PLATFORMS}
        self.photos = {}  # Facebook feed photo id -> approved sha256
        self.containers = {}
        self.lose = set()  # requests whose answer is lost after Meta acted
        self.clock = START

    def make(self, platform, sha):
        sid = str(next(IDS))
        self.stories[platform].append(dict(id=sid, created=self.clock, sha=sha))
        return sid

    def count(self, platform, sha):
        return sum(1 for s in self.stories[platform] if s["sha"] == sha)


class FacebookClient:
    def __init__(self, meta):
        self.meta = meta

    def read_stories(self):
        return [
            dict(id=s["id"], created=s["created"], media_id="")
            for s in self.meta.stories["facebook"]
        ]

    def read_feed(self, kind):
        return []

    def publish_story(self, content):
        sid = self.meta.make("facebook", content.image_sha256)
        if "facebook" in self.meta.lose:
            self.meta.lose.discard("facebook")
            raise requests.exceptions.ReadTimeout("answer lost")
        return sid

    def photo_image_url(self, photo_id):
        return f"https://scontent.xx.fbcdn.net/v/{photo_id}.jpg"


class InstagramClient:
    def __init__(self, meta):
        self.meta = meta

    def read_stories(self):
        return [dict(id=s["id"], created=s["created"]) for s in self.meta.stories["instagram"]]

    def read_feed(self, kind):
        return []

    def start_story(self, content):
        photo = content.image_url.rsplit("/", 1)[-1].split(".")[0]
        cid = f"c{next(IDS)}"
        self.meta.containers[cid] = self.meta.photos[photo]
        return cid

    def finish_story(self, container_id):
        sid = self.meta.make("instagram", self.meta.containers.pop(container_id))
        if "instagram" in self.meta.lose:
            self.meta.lose.discard("instagram")
            raise requests.exceptions.ReadTimeout("answer lost")
        return sid


class World:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.db = open_queue_db(tmp_path)
        ms.init_ledger(self.db)
        self.meta = Meta()
        self.fb, self.ig = FacebookClient(self.meta), InstagramClient(self.meta)
        self.alerts = []
        self.jobs = 0

    def now(self):
        return self.meta.clock

    def later(self, minutes):
        self.meta.clock += timedelta(minutes=minutes)

    def job(self, sha, name=None):
        """A Picker photo's Facebook feed post, confirmed: its delivery row."""
        self.jobs += 1
        photo = str(900 + self.jobs)
        self.meta.photos[photo] = sha
        path = self.tmp / f"{sha[:8]}.jpg"
        path.write_bytes(b"\xff\xd8\xff" + sha.encode() + b"\xff\xd9")
        row = dict(
            id=self.jobs, project_name=name or f"media-bridge-job{self.jobs}",
            platform_post_id=f"111_{photo}", published_at=self.now().isoformat(),
            upload_kind="facebook_page_photo", platform_upload_id=photo,
        )  # fmt: skip
        return (
            row,
            dict(caption=f"Picked photo number {self.jobs} on the road", media_sha256=sha),
            path,
        )

    def step(self, row, request, path):
        return ms.photo_story_step(
            self.db, "facebook", client=self.fb, instagram_client=self.ig,
            alert=self.alerts.append, image_file=lambda _: path,
            surfaces=ms.parse_surfaces(None), now=self.now,
        )(row, request)  # fmt: skip

    def recurring(self):
        return ms.post_stories(
            self.db, ms.photo_contents(self.db, self.now()), surfaces=ms.parse_surfaces(None),
            clients={"facebook": self.fb, "instagram": self.ig}, alert=self.alerts.append,
            now=self.now,
        )  # fmt: skip


def _sha(n):
    return hashlib.sha256(f"photo {n}".encode()).hexdigest()


def assert_one_story_each(world, shas):
    """The gate: every approved photo has exactly one story on each platform."""
    for sha in shas:
        for platform in PLATFORMS:
            found = world.meta.count(platform, sha)
            assert found == 1, f"{found} {platform} stories of photo {sha[:8]}"


def test_one_job_gets_one_story_on_each_platform(tmp_path):
    world = World(tmp_path)
    world.step(*world.job(_sha(1)))
    assert_one_story_each(world, [_sha(1)])
    assert not world.alerts


def test_a_rerun_of_the_step_and_later_passes_post_nothing_more(tmp_path):
    world = World(tmp_path)
    job = world.job(_sha(1))
    world.step(*job)
    world.step(*job)  # the delivery's confirmation runs its step again
    for minutes in (1, 5, 40):
        world.later(minutes)
        world.recurring()
    assert_one_story_each(world, [_sha(1)])
    assert not world.alerts


def test_a_recurring_pass_alone_posts_both_stories_once(tmp_path):
    world = World(tmp_path)
    row, request, path = world.job(_sha(1))
    world.fb.publish_story = _boom  # the step's own pass fails; the recurring pass asks
    world.step(row, request, path)
    del world.fb.publish_story
    world.later(1)
    world.recurring()
    world.recurring()
    assert_one_story_each(world, [_sha(1)])


def _boom(content):
    raise ms.StoryNotSentError("not sent", again_now=False)


@pytest.mark.parametrize("arrival", ["one after the other", "second while first is claimed"])
def test_the_same_photo_arriving_as_two_jobs_gets_one_story_each_platform(tmp_path, arrival):
    world = World(tmp_path)
    first, second = world.job(_sha(1)), world.job(_sha(1))
    if arrival == "one after the other":
        world.step(*first)
        world.later(3)
        world.step(*second)
    else:  # the first job claimed both stories and its pass is still on it
        for surface in ("facebook_story", "instagram_story"):
            assert ms._reserve(world.db, first[0]["project_name"], surface, world.now(), _sha(1))
        world.step(*second)
        assert world.meta.count("facebook", _sha(1)) == world.meta.count("instagram", _sha(1)) == 0
        for surface in ("facebook_story", "instagram_story"):
            ms._release(world.db, first[0]["project_name"], surface)
        world.step(*first)
    for _ in range(2):
        world.later(10)
        world.recurring()
    assert_one_story_each(world, [_sha(1)])
    for surface in ("facebook_story", "instagram_story"):
        assert ms.recorded(world.db, second[0]["project_name"], surface)["state"] == ms.DUPLICATE
    said = [a for a in world.alerts if "no second story posted" in a]
    assert len(said) == 2, world.alerts  # once per platform, never repeated


def test_different_photos_each_get_their_own_stories(tmp_path):
    world = World(tmp_path)
    for n in (1, 2, 3):
        world.step(*world.job(_sha(n)))
        world.later(1)
    world.recurring()
    assert_one_story_each(world, [_sha(1), _sha(2), _sha(3)])


@pytest.mark.parametrize("platform", PLATFORMS)
def test_an_answer_lost_after_meta_made_the_story_is_read_back_never_resent(tmp_path, platform):
    world = World(tmp_path)
    world.meta.lose.add(platform)
    world.step(*world.job(_sha(1)))
    assert ms.recorded(world.db, "media-bridge-job1", ms.STORY[platform])["state"] == ms.UNCONFIRMED
    for minutes in (1, 40):
        world.later(minutes)
        world.recurring()
    assert_one_story_each(world, [_sha(1)])
    assert ms.recorded(world.db, "media-bridge-job1", ms.STORY[platform])["state"] == ms.LIVE


@pytest.mark.parametrize("platform", PLATFORMS)
def test_a_crash_after_the_claim_is_settled_by_the_account_and_posts_once(tmp_path, platform):
    """The pass died after its claim, before its request: whether the request
    went out is unknown, so nothing is sent while a running pass may still hold it
    (``VERIFY_WINDOW``). Then the account is read: no story from that attempt shows,
    so the story is posted once (owner, 2026-12-06: never dropped, never twice),
    the lost answer is said once, and the same photo as another job is still
    refused. Exactly one, never two."""
    world = World(tmp_path)
    row, request, path = world.job(_sha(1))
    surface = ms.STORY[platform]
    assert ms._reserve(world.db, row["project_name"], surface, world.now(), _sha(1))
    world.step(row, request, path)  # the delivery's step runs after the crash
    world.step(*world.job(_sha(1)))  # and the same photo arrives again
    world.later(1)
    world.recurring()
    assert world.meta.count(platform, _sha(1)) == 0, "a pass may still hold the claim"
    for minutes in (40, 40, 40):
        world.later(minutes)
        world.recurring()
    other = "instagram" if platform == "facebook" else "facebook"
    assert world.meta.count(platform, _sha(1)) == 1
    assert world.meta.count(other, _sha(1)) == 1
    assert ms._asset_owner(world.db, _sha(1), surface) == row["project_name"]
    lost = [a for a in world.alerts if "answer was lost" in a]
    assert len(lost) == 1 and surface in lost[0]


def test_a_photo_refused_for_good_frees_its_claim(tmp_path):
    """Nothing was made for a refused story, so the photo is not held."""
    world = World(tmp_path)
    world.ig.start_story = _refused
    world.step(*world.job(_sha(1)))
    assert ms.recorded(world.db, "media-bridge-job1", "instagram_story")["state"] == ms.REFUSED
    assert ms._asset_owner(world.db, _sha(1), "instagram_story") is None
    assert ms._asset_owner(world.db, _sha(1), "facebook_story") == "media-bridge-job1"


def _refused(content):
    raise ms.StoryNotSentError("refused", permanent=True)


def test_two_stories_of_one_photo_on_the_surface_are_said_once(tmp_path):
    """After posting, the read must show exactly one story of the post: a second
    one there (Meta's own, or posted by hand) is one alert; nothing is deleted."""
    world = World(tmp_path)
    row, request, path = world.job(_sha(1))
    real = world.ig.finish_story

    def finish(container_id):
        sid = real(container_id)
        world.meta.make("instagram", "made by hand")  # appears with ours
        return sid

    world.ig.finish_story = finish
    world.step(row, request, path)
    world.later(40)
    world.recurring()
    said = [a for a in world.alerts if "2 stories of one approved photo" in a]
    assert len(said) == 1 and "instagram_story" in said[0]
    assert len(world.meta.stories["instagram"]) == 2, "nothing deleted"


def test_the_claim_is_a_unique_key_on_photo_and_surface(tmp_path):
    db = open_queue_db(tmp_path)
    ms.init_ledger(db)
    keys = [r[5] for r in db.execute("PRAGMA table_info(meta_story_assets)")]
    names = [r[1] for r in db.execute("PRAGMA table_info(meta_story_assets)")]
    assert dict(zip(names, keys))["sha256"] == 1 and dict(zip(names, keys))["surface"] == 2
    assert ms._reserve(db, "a", "instagram_story", START, _sha(1))
    assert not ms._reserve(db, "b", "instagram_story", START, _sha(1))
    assert ms.recorded(db, "b", "instagram_story") is None
