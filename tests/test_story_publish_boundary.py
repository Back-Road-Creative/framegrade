"""A story is never dropped and never posted twice (owner, 2026-12-06: "ensure the
retries" and "duplicates. No duplicates.").

2026-12-06: the Irish cows reel's Instagram story got Meta's error #4
("Application request limit reached") at its container status read, before
``media_publish`` was called; it was filed as "sent, answer lost", never asked
again, and the 12 h window closed on it. These tests hold the line that caused it:
a failure before the publish call is not sent and is asked again; only a failure
of the publish call itself is unconfirmed, and that is settled by reading the
account, never by a blind re-post.

The fault-injection tests fail every request of every story flow in turn through
the real story clients, so a new request added before the publish call without
being classed "not sent" fails here; the source gates fail when ``unconfirmed`` is
written anywhere but its one funnel, or a publish request bypasses ``publish_call``.
"""

from __future__ import annotations

import ast
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests

from gomoveshift.publishing import facebook_adapter, instagram_adapter
from gomoveshift.publishing import meta_story_clients as clients_mod
from gomoveshift.publishing import meta_surfaces as ms
from gomoveshift.publishing.meta_graph import META_THROTTLE_CODES, throttle_wait

GRAPH = "https://graph.facebook.com/v21.0"
CREDS = dict(page_id="111", ig_user_id="222", page_access_token="tok", graph_version="v21.0")  # noqa: S106
EMPTY = {"data": []}
START = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
ALL = {t: {s: ms.PIPELINE for s in ms.SURFACES} for t in ms.CONTENT_TYPES}
PHOTO_URL = "https://gomoveshift.com/media/cows.jpg"
JPEG = b"\xff\xd8\xff\xe0" + b"cows" * 64 + b"\xff\xd9"
FB_RUPLOAD = "https://rupload.facebook.com/video-upload/v21.0/vs1"
IG_RUPLOAD = "https://rupload.facebook.com/ig-api-upload/v21.0/c1"
LIMIT = {"error": {"code": 4, "message": "(#4) Application request limit reached"}}
QUOTA = {"data": [{"quota_usage": 3, "config": {"quota_total": 100}}]}


class Response:
    def __init__(self, body, status=200, headers=None):
        self.status_code, self._body, self.text = status, body, json.dumps(body)
        self.headers = headers or {}

    def json(self):
        return self._body


def throttled(headers=None):
    return Response(LIMIT, status=403, headers=headers)


class Session:
    """Scripted Graph answers, consumed in order; ``fail`` maps a request number
    (from 0) to the failure that request gets instead (raised, or a Response)."""

    def __init__(self, answers, fail=None):
        self.answers = {k: list(v) for k, v in answers.items()}
        self.fail = dict(fail or {})
        self.sent = []

    def _call(self, method, url, kwargs):
        key = (method, url.split("?")[0])
        index = len(self.sent)
        self.sent.append((key, kwargs))
        if index in self.fail:
            failure = self.fail.pop(index)
            if isinstance(failure, BaseException):
                raise failure
            return failure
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

    def publishes(self):
        return [i for i, (key, kw) in enumerate(self.sent) if _is_publish(key, kw)]


def _is_publish(key, kwargs):
    method, url = key
    if method != "POST":
        return False
    if url.endswith(("/photo_stories", "/media_publish")):
        return True
    return url.endswith("/video_stories") and (kwargs.get("data") or {}).get("upload_phase") == (
        "finish"
    )


class Clock:
    def __init__(self, moment):
        self.moment = moment

    def __call__(self):
        return self.moment


# --- the five story flows, through the real clients ---------------------------


def _fb_answers():
    return {
        ("GET", f"{GRAPH}/111/stories"): [EMPTY] * 30,
        ("GET", f"{GRAPH}/111/posts"): [EMPTY] * 30,
        ("GET", f"{GRAPH}/111/video_reels"): [EMPTY] * 30,
        ("POST", f"{GRAPH}/111/photos"): [{"id": "5150"}] * 6,
        ("POST", f"{GRAPH}/111/photo_stories"): [{"success": True, "post_id": "8080"}] * 6,
        ("POST", f"{GRAPH}/111/video_stories"): [
            {"video_id": "vs1", "upload_url": FB_RUPLOAD},
            {"success": True, "post_id": "8080"},
        ]
        * 6,
        ("POST", FB_RUPLOAD): [{"success": True}] * 6,
    }


def _ig_answers():
    return {
        ("GET", f"{GRAPH}/222/stories"): [EMPTY] * 30,
        ("GET", f"{GRAPH}/222/media"): [EMPTY] * 30,
        ("POST", f"{GRAPH}/222/media"): [{"id": "c1", "uri": IG_RUPLOAD}] * 6,
        ("POST", IG_RUPLOAD): [{"success": True}] * 6,
        ("GET", f"{GRAPH}/c1"): [{"status_code": "FINISHED", "id": "c1"}] * 12,
        ("GET", f"{GRAPH}/222/content_publishing_limit"): [QUOTA] * 12,
        ("POST", f"{GRAPH}/222/media_publish"): [{"id": "1799"}] * 6,
    }


def _content(tmp_path, platform, kind, *, url=PHOTO_URL, live=START):
    feed = {platform: ms.FeedPost("111_900" if platform == "facebook" else "1790", live)}
    if kind == "photo":
        path = tmp_path / "cows.jpg"
        path.write_bytes(JPEG)
        import hashlib

        return ms.Content(
            key="day-reel-cows", kind="photo", feed=feed, match_texts=("Irish cows",),
            image_url=url, image_path=path, image_sha256=hashlib.sha256(JPEG).hexdigest(),
        )  # fmt: skip
    video = tmp_path / "cows.mp4"
    video.write_bytes(b"\0" * 64)
    return ms.Content(
        key="day-reel-cows", kind="video", feed=feed, match_texts=("Irish cows",),
        video_path=video, video_seconds=30.0,
    )  # fmt: skip


FLOWS = {
    # flow: (platform, kind, photo address)
    "facebook_photo_by_url": ("facebook", "photo", PHOTO_URL),
    "facebook_photo_by_bytes": ("facebook", "photo", None),
    "facebook_video": ("facebook", "video", None),
    "instagram_photo": ("instagram", "photo", PHOTO_URL),
    "instagram_video": ("instagram", "video", None),
}


def _client(platform, session):
    maker = {
        "facebook": clients_mod.FacebookStoryClient,
        "instagram": clients_mod.InstagramStoryClient,
    }
    return maker[platform](CREDS, session=session)


def _run(db, content, platform, session, at, alerts):
    return ms.post_stories(
        db, [content], surfaces=ALL, clients={platform: _client(platform, session)},
        alert=alerts.append, now=Clock(at),
    )  # fmt: skip


def _answers(platform):
    return _fb_answers() if platform == "facebook" else _ig_answers()


def _happy(tmp_path, flow):
    platform, kind, url = FLOWS[flow]
    session = Session(_answers(platform))
    db = sqlite3.connect(":memory:")
    _run(db, _content(tmp_path, platform, kind, url=url), platform, session,
         START + timedelta(minutes=20), [])  # fmt: skip
    assert len(session.publishes()) == 1
    return len(session.sent), session.publishes()[0]


@pytest.mark.parametrize("flow", sorted(FLOWS))
def test_each_flow_publishes_once_through_exactly_one_publish_request(tmp_path, flow):
    total, publish = _happy(tmp_path, flow)
    assert publish < total


def _faults():
    for flow in sorted(FLOWS):
        for kind in ("network", "rate_limit"):
            yield flow, kind


@pytest.mark.parametrize("flow,kind", list(_faults()))
def test_a_failure_before_the_publish_call_is_never_recorded_sent_and_is_asked_again(
    tmp_path, flow, kind
):
    """Every request of the flow fails in turn. Before the publish request: never
    ``unconfirmed`` or live without a publish; a later pass posts exactly once.
    At the publish request: ``unconfirmed``. After it: live."""
    platform, content_kind, url = FLOWS[flow]
    total, publish = _happy(tmp_path, flow)
    surface = ms.STORY[platform]
    for index in range(total):
        failure = (
            requests.exceptions.ConnectionError("connection reset")
            if kind == "network"
            else throttled()
        )
        session = Session(_answers(platform), fail={index: failure})
        db, alerts = sqlite3.connect(":memory:"), []
        content = _content(tmp_path, platform, content_kind, url=url)
        _run(db, content, platform, session, START + timedelta(minutes=20), alerts)
        mark = ms.recorded(db, content.key, surface)
        state = mark["state"] if mark else None
        sent = session.publishes()
        where = f"{flow}: request {index} ({session.sent[index][0]}) failed ({kind})"
        if index < publish:
            assert state != ms.UNCONFIRMED, f"{where}: a pre-publish failure filed as sent"
            assert len(sent) <= 1, where
            assert state != ms.LIVE or len(sent) == 1, f"{where}: live with no publish"
            for hours in (2, 4):  # later passes, past any backoff, inside the window
                _run(db, content, platform, session, START + timedelta(hours=hours), alerts)
            assert len(session.publishes()) == 1, f"{where}: not posted exactly once"
            assert ms.recorded(db, content.key, surface)["state"] == ms.LIVE, where
        elif index == publish:
            assert state == ms.UNCONFIRMED, f"{where}: the publish call's failure"
            assert len(sent) == 1, where
        else:
            assert state == ms.LIVE and len(sent) == 1, where


# --- the incident, replayed --------------------------------------------------


def test_the_cows_reel_rate_limit_at_the_container_status_is_retried_and_posts_once(tmp_path):
    """Error #4 at the container status read (before media_publish): the container
    is kept, Instagram is left alone for the pass, and the story is published once
    after the backoff, through the same container. No alert."""
    answers = _ig_answers()
    answers[("GET", f"{GRAPH}/c1")] = [throttled(), {"status_code": "FINISHED", "id": "c1"}]
    answers[("GET", f"{GRAPH}/222/stories")] = [EMPTY, EMPTY] + [{"data": [{"id": "1799"}]}] * 5
    session, db, alerts = Session(answers), sqlite3.connect(":memory:"), []
    content = _content(tmp_path, "instagram", "video")
    first = _run(db, content, "instagram", session, START + timedelta(minutes=10), alerts)
    mark = ms.recorded(db, content.key, "instagram_story")
    assert (mark["state"], mark["post_id"]) == (ms.CONTAINER, "c1")
    assert ms._when(mark["retry_after"]) > START + timedelta(minutes=10)
    assert "instagram" in first.throttled and not session.publishes() and not alerts
    early = _run(db, content, "instagram", session, START + timedelta(minutes=11), alerts)
    assert early.waiting == 1 and not session.publishes(), "waits out the backoff"
    _run(db, content, "instagram", session, START + timedelta(minutes=30), alerts)
    _run(db, content, "instagram", session, START + timedelta(hours=2), alerts)
    assert len(session.publishes()) == 1
    creates = [k for k, _ in session.sent if k == ("POST", f"{GRAPH}/222/media")]
    assert len(creates) == 1, "the same container, never a second"
    assert ms.recorded(db, content.key, "instagram_story")["state"] == ms.LIVE
    assert not alerts


def test_a_rate_limit_waits_as_long_as_meta_says(tmp_path):
    usage = json.dumps({"111": [{"type": "pages", "estimated_time_to_regain_access": 45}]})
    answers = _fb_answers()
    answers[("POST", f"{GRAPH}/111/photos")] = [
        throttled({"X-Business-Use-Case-Usage": usage}), {"id": "5150"},
    ]  # fmt: skip
    session, db, alerts = Session(answers), sqlite3.connect(":memory:"), []
    content = _content(tmp_path, "facebook", "photo")
    at = START + timedelta(minutes=20)
    _run(db, content, "facebook", session, at, alerts)
    mark = ms.recorded(db, content.key, "facebook_story")
    assert mark["state"] == ms.THROTTLED
    assert ms._when(mark["retry_after"]) == at + timedelta(minutes=45)
    _run(db, content, "facebook", session, at + timedelta(minutes=30), alerts)
    assert not session.publishes(), "Meta's 45 minutes, not our 5"
    _run(db, content, "facebook", session, at + timedelta(minutes=46), alerts)
    assert len(session.publishes()) == 1 and not alerts


def test_a_rate_limit_that_lasts_backs_off_alerts_once_then_still_posts_once(tmp_path):
    answers = _fb_answers()
    answers[("POST", f"{GRAPH}/111/photos")] = [throttled()] * ms.RETRY_BUDGET + [{"id": "5150"}]
    session, db, alerts = Session(answers), sqlite3.connect(":memory:"), []
    content = _content(tmp_path, "facebook", "photo")
    clock, waits = START + timedelta(minutes=20), []
    for _ in range(ms.RETRY_BUDGET + 3):
        _run(db, content, "facebook", session, clock, alerts)
        mark = ms.recorded(db, content.key, "facebook_story")
        if mark["state"] != ms.THROTTLED:
            break
        retry = ms._when(mark["retry_after"])
        waits.append(retry - clock)
        clock = retry
    assert waits == sorted(waits) and waits[0] == ms.RETRY_FIRST
    assert max(waits) == ms.RETRY_LONGEST
    assert len(session.publishes()) == 1
    assert ms.recorded(db, content.key, "facebook_story")["state"] == ms.LIVE
    assert len(alerts) == 1 and "no other route" in alerts[0]


def test_a_throttled_read_leaves_the_platform_alone_for_the_pass_without_an_alert(tmp_path):
    answers = _fb_answers()
    answers[("GET", f"{GRAPH}/111/stories")] = [throttled()] + [EMPTY] * 10
    session, db, alerts = Session(answers), sqlite3.connect(":memory:"), []
    one = _content(tmp_path, "facebook", "photo")
    two = ms.Content(**{**one.__dict__, "key": "day-reel-two", "image_sha256": "f" * 64})
    result = ms.post_stories(
        db, [one, two], surfaces=ALL, clients={"facebook": _client("facebook", session)},
        alert=alerts.append, now=Clock(START + timedelta(minutes=20)),
    )  # fmt: skip
    assert len(session.sent) == 1, "the second content sends nothing this pass"
    assert result.waiting == 1 and not alerts and "facebook" in result.throttled
    for _ in range(3):
        ms.post_stories(
            db, [one, two], surfaces=ALL, clients={"facebook": _client("facebook", session)},
            alert=alerts.append, now=Clock(START + timedelta(minutes=30)),
        )  # fmt: skip
    assert len(session.publishes()) == 2 and not alerts


# --- an ambiguous publish is settled by the account --------------------------


class Account:
    """One platform's stories as Meta keeps them; ``lose`` loses the next answer
    after Meta made the story."""

    def __init__(self, clock):
        self.clock, self.stories, self.lose, self.published = clock, [], 0, 0

    def read_stories(self):
        return list(self.stories)

    def read_feed(self, kind):
        return []

    def publish_story(self, content):
        self.published += 1
        sid = f"s{self.published}"
        self.stories.append(dict(id=sid, created=self.clock.moment, media_id=""))
        if self.lose:
            self.lose -= 1
            raise ms.StoryPublishUnknownError("photo_stories: ReadTimeout: read timed out")
        return sid


@pytest.mark.parametrize("platform", ["facebook", "instagram"])
def test_an_ambiguous_publish_that_made_the_story_is_confirmed_and_never_reposted(
    tmp_path, platform
):
    clock = Clock(START + timedelta(hours=3))  # far from the feed post's own minute
    account = Account(clock)
    account.lose = 1
    db, alerts = sqlite3.connect(":memory:"), []
    content = _content(tmp_path, platform, "photo")
    surface = ms.STORY[platform]

    def run():
        return ms.post_stories(db, [content], surfaces=ALL, clients={platform: account},
                               alert=alerts.append, now=clock)  # fmt: skip

    run()
    assert ms.recorded(db, content.key, surface)["state"] == ms.UNCONFIRMED
    for minutes in (5, 40, 60, 120):
        clock.moment += timedelta(minutes=minutes)
        run()
    assert account.published == 1, "never posted twice"
    mark = ms.recorded(db, content.key, surface)
    assert (mark["state"], mark["post_id"]) == (ms.LIVE, "s1")


@pytest.mark.parametrize("platform", ["facebook", "instagram"])
def test_an_ambiguous_publish_that_made_nothing_is_posted_again_exactly_once(tmp_path, platform):
    clock = Clock(START + timedelta(hours=3))
    account = Account(clock)
    db, alerts = sqlite3.connect(":memory:"), []
    content = _content(tmp_path, platform, "photo")
    surface = ms.STORY[platform]

    def lost(content):
        account.publish_story = Account.publish_story.__get__(account)
        raise ms.StoryPublishUnknownError("photo_stories: ConnectionError: reset")

    account.publish_story = lost  # Meta made nothing, the answer was lost
    run = lambda: ms.post_stories(  # noqa: E731
        db, [content], surfaces=ALL, clients={platform: account}, alert=alerts.append, now=clock
    )
    run()
    assert ms.recorded(db, content.key, surface)["state"] == ms.UNCONFIRMED
    clock.moment += timedelta(minutes=5)
    run()
    assert account.published == 0, "not judged before VERIFY_WINDOW"
    for minutes in (40, 60, 120, 240):
        clock.moment += timedelta(minutes=minutes)
        run()
    assert account.published == 1
    assert ms.recorded(db, content.key, surface)["state"] == ms.LIVE
    assert len([a for a in alerts if "answer was lost" in a]) == 1


def test_an_unreadable_account_never_reposts_a_lost_answer(tmp_path):
    clock = Clock(START + timedelta(hours=3))
    account = Account(clock)
    account.lose = 1
    db, alerts = sqlite3.connect(":memory:"), []
    content = _content(tmp_path, "facebook", "photo")
    ms.post_stories(db, [content], surfaces=ALL, clients={"facebook": account},
                    alert=alerts.append, now=clock)  # fmt: skip
    account.stories.clear()  # whatever is live, the read fails

    def broken():
        raise requests.exceptions.ConnectionError("reset")

    account.read_stories = broken
    for minutes in (40, 60, 120):
        clock.moment += timedelta(minutes=minutes)
        ms.post_stories(db, [content], surfaces=ALL, clients={"facebook": account},
                        alert=alerts.append, now=clock)  # fmt: skip
    assert account.published == 1, "no read, no re-post"
    assert ms.recorded(db, content.key, "facebook_story")["state"] == ms.UNCONFIRMED


# --- the window is Meta's 24 h, for the pass and the repair alike ------------


def test_a_story_twenty_hours_after_its_feed_post_is_still_posted(tmp_path):
    session, db = Session(_fb_answers()), sqlite3.connect(":memory:")
    content = _content(tmp_path, "facebook", "photo")
    _run(db, content, "facebook", session, START + timedelta(hours=20), [])
    assert len(session.publishes()) == 1
    assert ms.STORY_POST_WINDOW == timedelta(hours=24)


def test_past_the_window_nothing_is_posted_and_it_is_said_once(tmp_path):
    session, db, alerts = Session(_fb_answers()), sqlite3.connect(":memory:"), []
    content = _content(tmp_path, "facebook", "photo")
    for _ in range(2):
        _run(db, content, "facebook", session, START + ms.STORY_POST_WINDOW + timedelta(minutes=5),
             alerts)  # fmt: skip
    assert session.sent == [] and len(alerts) == 1 and "window closed" in alerts[0]
    assert ms.recorded(db, content.key, "facebook_story")["state"] == ms.MISSED


def test_share_story_posts_inside_the_24_hour_window_and_refuses_after(tmp_path):
    content = _content(tmp_path, "facebook", "photo")
    session, db = Session(_fb_answers()), sqlite3.connect(":memory:")
    line = ms.share_story(db, content, "facebook", client=_client("facebook", session),
                          alert=lambda _: None, now=Clock(START + timedelta(hours=20)),
                          apply=True)  # fmt: skip
    assert len(session.publishes()) == 1 and "live" in line
    late, db2 = Session(_fb_answers()), sqlite3.connect(":memory:")
    ms.share_story(db2, content, "facebook", client=_client("facebook", late),
                   alert=lambda _: None, now=Clock(START + timedelta(hours=25)), apply=True)  # fmt: skip
    assert late.publishes() == []


def test_share_story_never_reposts_a_lost_answer_that_made_the_story(tmp_path):
    clock = Clock(START + timedelta(hours=3))
    account = Account(clock)
    account.lose = 1
    db = sqlite3.connect(":memory:")
    content = _content(tmp_path, "facebook", "photo")
    ms.post_stories(db, [content], surfaces=ALL, clients={"facebook": account},
                    alert=lambda _: None, now=clock)  # fmt: skip
    for minutes in (5, 60):
        clock.moment += timedelta(minutes=minutes)
        ms.share_story(db, content, "facebook", client=account, alert=lambda _: None,
                       now=clock, apply=True)  # fmt: skip
    assert account.published == 1


def test_a_story_missed_under_the_old_twelve_hour_window_is_asked_again(tmp_path):
    session, db = Session(_fb_answers()), sqlite3.connect(":memory:")
    content = _content(tmp_path, "facebook", "photo")
    ms.init_ledger(db)
    ms._set(db, content.key, "facebook_story", ms.MISSED, None,
            "feed post live too long ago; story not posted", now=START + timedelta(hours=13))  # fmt: skip
    _run(db, content, "facebook", session, START + timedelta(hours=14), [])
    assert len(session.publishes()) == 1


def test_the_story_window_is_one_constant():
    root = Path(ms.__file__).resolve().parents[1]
    copies = []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "STORY_POST_WINDOW =" in text and path.name != "meta_surfaces.py":
            copies.append(str(path))
    assert copies == []
    from gomoveshift.publishing import post_receipt

    assert post_receipt.STORY_READABLE_FOR is ms.STORY_POST_WINDOW


# --- the post-check: every live feed post has both stories -------------------


def test_a_feed_post_with_no_confirmed_story_past_the_grace_is_said_once(tmp_path):
    db, alerts = sqlite3.connect(":memory:"), []
    ms.init_ledger(db)
    content = _content(tmp_path, "facebook", "photo")
    content = ms.Content(
        **{
            **content.__dict__,
            "feed": {"facebook": content.feed["facebook"], "instagram": ms.FeedPost("1790", START)},
        }
    )
    ms._set(db, content.key, "facebook_story", ms.LIVE, "8080", ms.VERIFIED, now=START)
    result = ms.StoryResult()
    for _ in range(3):
        ms.story_gaps(db, [content], ["facebook", "instagram"], alerts.append,
                      Clock(START + ms.STORY_CONFIRM_GRACE + timedelta(minutes=1)), result)  # fmt: skip
    assert len(alerts) == 1 and "instagram_story" in alerts[0] and "no story" in alerts[0]
    fresh, early = sqlite3.connect(":memory:"), []
    ms.init_ledger(fresh)
    ms.story_gaps(fresh, [content], ["facebook", "instagram"], early.append,
                  Clock(START + ms.STORY_CONFIRM_GRACE - timedelta(minutes=1)), ms.StoryResult())  # fmt: skip
    assert early == [], "inside the grace period: nothing said"


def test_a_confirmed_or_already_alerted_story_is_not_said_again_by_the_post_check(tmp_path):
    db, alerts = sqlite3.connect(":memory:"), []
    ms.init_ledger(db)
    content = _content(tmp_path, "instagram", "photo")
    ms._set(db, content.key, "instagram_story", ms.REFUSED, None, "refused", now=START)
    ms._alert_once(db, content.key, "instagram_story", "story_failed", "said", lambda _: None,
                   ms.StoryResult(), START)  # fmt: skip
    ms.story_gaps(db, [content], ["instagram"], alerts.append, Clock(START + timedelta(hours=2)),
                  ms.StoryResult())  # fmt: skip
    assert alerts == []


# --- Meta's throttle codes ---------------------------------------------------


@pytest.mark.parametrize("code", sorted(META_THROTTLE_CODES))
def test_every_documented_page_and_instagram_throttle_code_is_a_rate_limit(code):
    body = {"error": {"code": code, "message": "throttled"}}
    with pytest.raises(facebook_adapter.FacebookRateLimitedError):
        facebook_adapter._raise_for_graph_error(400, body)
    with pytest.raises(instagram_adapter.InstagramRateLimitedError):
        instagram_adapter._raise_for_graph_error(400, body)
    assert {4, 17, 32, 613, 80001, 80002} <= META_THROTTLE_CODES


def test_metas_wait_is_read_from_retry_after_and_the_business_use_case_header():
    assert throttle_wait(Response({}, headers={"Retry-After": "120"})) == 120
    usage = json.dumps({"1": [{"estimated_time_to_regain_access": 3}, {"x": 1}]})
    assert throttle_wait(Response({}, headers={"X-Business-Use-Case-Usage": usage})) == 180
    assert throttle_wait(Response({}, headers={"X-Business-Use-Case-Usage": "{"})) is None
    assert throttle_wait(object()) is None


# --- source gates ------------------------------------------------------------

SURFACES_PY = Path(ms.__file__)
CLIENTS_PY = Path(clients_mod.__file__)


def _parents(tree):
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


def _ancestors(node, parents):
    while node in parents:
        node = parents[node]
        yield node


def unconfirmed_writes_outside_the_funnel(source: str) -> list:
    """Problems: ``UNCONFIRMED`` passed to any call outside ``_lost``; ``_lost``
    called anywhere but a handler for the publish call's failure (``except
    StoryPublishUnknownError``, or ``except Exception`` after an ``except
    StoryNotSentError`` of the same ``try``)."""
    tree = ast.parse(source)
    parents, problems = _parents(tree), []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = next((a for a in _ancestors(node, parents) if isinstance(a, ast.FunctionDef)), None)
        args = list(node.args) + [k.value for k in node.keywords]
        if any(isinstance(a, ast.Name) and a.id == "UNCONFIRMED" for a in args):
            if fn is None or fn.name != "_lost":
                problems.append(f"line {node.lineno}: unconfirmed written outside _lost")
        if isinstance(node.func, ast.Name) and node.func.id == "_lost":
            handler = next(
                (a for a in _ancestors(node, parents) if isinstance(a, ast.ExceptHandler)), None
            )
            kind = getattr(getattr(handler, "type", None), "id", None)
            ok = kind == "StoryPublishUnknownError"
            if kind == "Exception":
                trial = parents.get(handler)
                before = trial.handlers[: trial.handlers.index(handler)]
                ok = any(getattr(h.type, "id", None) == "StoryNotSentError" for h in before)
            if not ok:
                problems.append(f"line {node.lineno}: _lost outside a publish-failure handler")
    return problems


def publish_requests_outside_publish_call(source: str) -> list:
    """Problems: a request to a publish endpoint not made inside
    ``publish_call(...)``; a ``publish_call`` holding anything but one request; a
    generic exception raised by a story client (a pre-publish failure must be
    ``StoryNotSentError``, the publish call's ``StoryPublishUnknownError``, a
    container already published ``StoryContainerPublishedError``)."""
    tree = ast.parse(source)
    parents, problems = _parents(tree), []
    allowed = {"StoryNotSentError", "StoryPendingError", "StoryPublishUnknownError",
               "StoryContainerPublishedError", "story_not_sent"}  # fmt: skip
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "_post":
            text = ast.unparse(node)
            publish = "photo_stories" in text or "media_publish" in text or "'finish'" in text
            inside = any(
                isinstance(a, ast.Call) and getattr(a.func, "id", None) == "publish_call"
                for a in _ancestors(node, parents)
            )
            if publish and not inside:
                problems.append(f"line {node.lineno}: publish request outside publish_call")
            if inside and not publish:
                problems.append(f"line {node.lineno}: a pre-publish request inside publish_call")
        if isinstance(node, ast.Raise) and node.exc is not None:
            target = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            name = getattr(target, "id", getattr(target, "attr", None))
            fn = next(
                (a for a in _ancestors(node, parents) if isinstance(a, ast.FunctionDef)), None
            )
            in_story = fn is not None and fn.name in (
                "publish_story", "start_story", "finish_story", "_unpublished_photo",
            )  # fmt: skip
            if in_story and name not in allowed:
                problems.append(f"line {node.lineno}: {name} raised by a story client")
    return problems


def test_unconfirmed_is_written_only_for_a_publish_calls_failure():
    assert unconfirmed_writes_outside_the_funnel(SURFACES_PY.read_text(encoding="utf-8")) == []


def test_every_publish_request_goes_through_publish_call_and_nothing_else_does():
    assert publish_requests_outside_publish_call(CLIENTS_PY.read_text(encoding="utf-8")) == []


def test_the_gates_would_catch_a_pre_publish_failure_filed_as_sent():
    source = SURFACES_PY.read_text(encoding="utf-8")
    bad = source.replace(
        "        _not_sent(conn, content, surface, exc, now, result, alert, tries=2 if exc.again_now else 1)",
        "        _set(conn, content.key, surface, UNCONFIRMED, None, 'lost', now=now())",
    )
    assert bad != source
    assert unconfirmed_writes_outside_the_funnel(bad)
    worse = source.replace(
        "        _not_sent(conn, content, surface, exc, now, result, alert, tries=2 if exc.again_now else 1)",
        "        return _lost(conn, content, surface, exc, now, result)",
    )
    assert worse != source and unconfirmed_writes_outside_the_funnel(worse)
    clients = CLIENTS_PY.read_text(encoding="utf-8")
    raw = clients.replace(
        "        try:\n            status = self.check_container_status(container_id)",
        "        status = self.check_container_status(container_id)\n        if not status:\n"
        "            raise RuntimeError('no status')\n        try:\n            pass",
    )
    assert raw != clients and publish_requests_outside_publish_call(raw)
    bypass = clients.replace("= publish_call(", "= _bypass(")
    assert bypass != clients and publish_requests_outside_publish_call(bypass)


# --- a confirmed lost answer is counted; a published container is found -------


@pytest.mark.parametrize("platform", ["facebook", "instagram"])
@pytest.mark.parametrize("second", [False, True])
def test_a_lost_answer_confirmed_from_the_account_is_counted_exactly_once(
    tmp_path, platform, second
):
    """The publish answer is lost; the account read finds the story. The same
    exactly-one check as a posted story runs on that read: a second story made since
    the request is said once (nothing deleted, nothing posted); one is silent."""
    clock = Clock(START + timedelta(hours=3))
    account = Account(clock)
    account.lose = 1
    db, alerts = sqlite3.connect(":memory:"), []
    content = _content(tmp_path, platform, "photo")
    surface = ms.STORY[platform]
    run = lambda: ms.post_stories(  # noqa: E731
        db, [content], surfaces=ALL, clients={platform: account}, alert=alerts.append, now=clock
    )
    run()
    if second:  # a second story of the same request (Meta made it twice)
        account.stories.append(dict(id="s9", created=clock.moment, media_id=""))
    for minutes in (5, 40, 60):
        clock.moment += timedelta(minutes=minutes)
        run()
    assert account.published == 1, "never posted again"
    assert ms.recorded(db, content.key, surface)["state"] == ms.LIVE
    counted = [a for a in alerts if "exactly one expected" in a]
    if second:
        assert len(counted) == 1 and "2 stories of one approved photo" in counted[0]
    else:
        assert counted == []


def _ig_stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%S+0000")


@pytest.mark.parametrize("shows", ["at_once", "a_pass_later", "never"])
def test_a_published_container_is_matched_on_the_account_not_by_its_own_id(tmp_path, shows):
    """``media_publish``'s answer is lost and no story reads back by
    ``VERIFY_WINDOW``; the container then says PUBLISHED. Its status names the
    container (c1), not the story (1799): the story is found on the account as the
    one made since the container, recorded with its own id, and nothing is
    published again. Only a story that never reads back is said (once)."""
    at = START + timedelta(hours=3)
    story = {"data": [{"id": "1799", "timestamp": _ig_stamp(at + timedelta(minutes=1))}]}
    reads = {"at_once": [EMPTY] * 3 + [story] * 10,
             "a_pass_later": [EMPTY] * 4 + [story] * 10,
             "never": [EMPTY] * 14}[shows]  # fmt: skip
    answers = _ig_answers()
    answers[("GET", f"{GRAPH}/222/stories")] = reads
    answers[("POST", f"{GRAPH}/222/media_publish")] = [requests.exceptions.ReadTimeout("lost")]
    answers[("GET", f"{GRAPH}/c1")] = [
        {"status_code": "FINISHED", "id": "c1"},
        {"status_code": "PUBLISHED", "id": "c1"},
        {"id": "c1", "permalink": "https://www.instagram.com/stories/x/1"},
    ]
    session, db, alerts = Session(answers), sqlite3.connect(":memory:"), []
    content = _content(tmp_path, "instagram", "photo")
    _run(db, content, "instagram", session, at, alerts)
    assert ms.recorded(db, content.key, "instagram_story")["state"] == ms.UNCONFIRMED
    clock = at
    for minutes in (30, 40, 40, 40):
        clock += timedelta(minutes=minutes)
        _run(db, content, "instagram", session, clock, alerts)
    assert len(session.publishes()) == 1, "never published again"
    mark = ms.recorded(db, content.key, "instagram_story")
    lost = [a for a in alerts if "answer was lost" in a]
    unseen = [a for a in alerts if "reads back" in a and "answer was lost" not in a]
    assert len(lost) == 1
    if shows == "never":
        assert (mark["state"], mark["post_id"]) == (ms.LIVE, "c1")
        assert len(unseen) == 1 and "container c1" in unseen[0]
    else:
        assert (mark["state"], mark["post_id"]) == (ms.LIVE, "1799")
        assert mark["source"].startswith(ms.VERIFIED)
        assert unseen == [] and not [a for a in alerts if "exactly one expected" in a]


def test_a_published_container_does_not_take_another_contents_story(tmp_path):
    """The only story made since the container is another content's (recorded):
    it is not taken as this one's."""
    at = START + timedelta(hours=3)
    other = {"data": [{"id": "1800", "timestamp": _ig_stamp(at + timedelta(minutes=1))}]}
    answers = _ig_answers()
    answers[("GET", f"{GRAPH}/222/stories")] = [EMPTY] * 3 + [other] * 10
    answers[("POST", f"{GRAPH}/222/media_publish")] = [requests.exceptions.ReadTimeout("lost")]
    answers[("GET", f"{GRAPH}/c1")] = [
        {"status_code": "FINISHED", "id": "c1"},
        {"status_code": "PUBLISHED", "id": "c1"},
        {"id": "c1", "permalink": "https://www.instagram.com/stories/x/1"},
    ]
    session, db, alerts = Session(answers), sqlite3.connect(":memory:"), []
    content = _content(tmp_path, "instagram", "photo")
    ms.init_ledger(db)
    ms._set(db, "someone-else", "instagram_story", ms.LIVE, "1800", ms.VERIFIED, now=at)
    _run(db, content, "instagram", session, at, alerts)
    _run(db, content, "instagram", session, at + timedelta(minutes=30), alerts)
    mark = ms.recorded(db, content.key, "instagram_story")
    assert (mark["state"], mark["post_id"], mark["source"]) == (
        ms.LIVE, "c1", ms.CONTAINER_UNSEEN,
    )  # fmt: skip
    assert len(session.publishes()) == 1


def test_a_container_published_with_no_id_in_its_status_is_never_published_again(tmp_path):
    answers = _ig_answers()
    answers[("GET", f"{GRAPH}/c1")] = [{"status_code": "PUBLISHED"}]
    session, db = Session(answers), sqlite3.connect(":memory:")
    client = _client("instagram", session)
    with pytest.raises(ms.StoryContainerPublishedError):
        client.finish_story("c1")
    assert session.publishes() == []


# --- a copied photo story's Facebook read refused for volume ------------------


def test_a_rate_limited_facebook_read_for_a_copied_story_backs_off_and_posts_once(tmp_path):
    """A Picker photo's Instagram story reads its Facebook photo's public copy first.
    Facebook refusing that read for volume (#4, Retry-After 30 min) is a rate limit
    like any other: throttled, Meta's wait kept, Facebook left alone for the pass,
    no alert; after the wait the story is posted once."""
    answers = _ig_answers()
    answers[("GET", f"{GRAPH}/900")] = [
        throttled({"Retry-After": "1800"}),
        {"images": [{"source": "https://scontent.xx.fbcdn.net/cows.jpg", "width": 1080,
                     "height": 1350}]},
    ]  # fmt: skip
    session, db, alerts = Session(answers), sqlite3.connect(":memory:"), []
    copy = ms.Content(
        key="media-bridge-p1", kind="photo", feed={"instagram": ms.FeedPost("111_900", START)},
        image_sha256="a" * 64, story_from="facebook", source_photo_id="900",
    )  # fmt: skip
    clients = {
        "facebook": _client("facebook", session),
        "instagram": _client("instagram", session),
    }
    at = START + timedelta(minutes=20)

    def run(when):
        return ms.post_stories(db, [copy], surfaces=ALL, clients=clients,
                               alert=alerts.append, now=Clock(when))  # fmt: skip

    first = run(at)
    mark = ms.recorded(db, copy.key, "instagram_story")
    assert mark["state"] == ms.THROTTLED
    assert ms._when(mark["retry_after"]) == at + timedelta(minutes=30), "Meta's wait"
    assert "facebook" in first.throttled and not alerts
    assert not [k for k, _ in session.sent if k[0] == "POST"], "nothing asked of Instagram"
    run(at + timedelta(minutes=10))
    assert not session.publishes(), "waits out Meta's 30 minutes"
    run(at + timedelta(minutes=31))
    assert len(session.publishes()) == 1 and not alerts
    assert ms.recorded(db, copy.key, "instagram_story")["state"] == ms.LIVE
