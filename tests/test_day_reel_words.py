"""The owner edits every word of a day reel before approving it, and what he edits is
exactly what posts: ``day-reels pending`` shows the whole word set with a digest, and
``day-reels edit-words`` rewrites the publish plan and the unposted first comments to it,
or refuses and writes nothing."""

from __future__ import annotations

import json

import pytest

from gomoveshift.publishing import day_reel_gate, day_reel_words
from gomoveshift.publishing.plan_io import load_publish_plan
from tests.test_day_reel_e2e import EVIDENCE, PROJECT, RECEIPT, World, _cli  # noqa: F401
from tests.test_day_reel_one_approval import _rerender
from tests.test_day_reels import FakeDrive, _request
from tests.test_day_reels import _fake_ffprobe, flag_without_a_font  # noqa: F401 (autouse)


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    yield w
    w.conn.close()


def _pending(world, tmp_path, capsys):
    assert _cli(world, tmp_path, "pending", "--json") == 0
    [reel] = json.loads(capsys.readouterr().out)["reels"]
    return reel


def _edit(world, tmp_path, capsys, reel, words, *, sha=None, digest=None):
    path = tmp_path / "words.json"
    path.write_text(json.dumps(words), encoding="utf-8")
    code = _cli(
        world, tmp_path, "edit-words", "--project", PROJECT,
        "--sha256", sha or reel["media_sha256"],
        "--words-digest", digest or reel["words_digest"], "--words-file", str(path),
    )  # fmt: skip
    return code, json.loads(capsys.readouterr().out)


def _words(reel, **over):
    words = {k: reel[k] for k in day_reel_words.WORD_FIELDS}
    words["first_comments"] = dict(reel["first_comments"])
    words.update(over)
    return words


def _plan_short(world):
    return load_publish_plan(world.rows()[0]["sidecar_path"]).shorts[0]


def _raw_short(world):
    return json.loads(open(world.rows()[0]["sidecar_path"], encoding="utf-8").read())["shorts"][0]


# --- pending: the whole word set ------------------------------------------------------


def test_pending_carries_every_word_and_a_digest_and_keeps_words(world, tmp_path, capsys):
    reel = _pending(world, tmp_path, capsys)
    short = _raw_short(world)
    assert reel["facebook_description"] == short["payloads"]["facebook"]["description"]
    assert reel["instagram_caption"] == short["payloads"]["instagram"]["caption"]
    assert reel["youtube_title"] == short["payloads"]["youtube"]["title"]
    assert reel["youtube_description"] == short["payloads"]["youtube"]["description"]
    assert reel["youtube_tags"] == short["payloads"]["youtube"]["tags"]
    assert set(reel["first_comments"]) == {"facebook", "instagram", "youtube"}
    assert reel["first_comments"]["facebook"] == short["first_comment_by_platform"]["facebook"]
    assert len(reel["words_digest"]) == 64
    assert set(reel["words"]) == set(day_reel_gate.PLATFORMS)  # unchanged for old consumers
    assert reel["words"]["youtube"] == reel["youtube_title"]


def test_the_digest_is_of_the_canonical_word_set(world, tmp_path, capsys):
    reel = _pending(world, tmp_path, capsys)
    words = _words(reel)
    assert day_reel_words.words_digest(words) == reel["words_digest"]
    assert day_reel_words.words_digest(_words(reel, youtube_title="x")) != reel["words_digest"]


# --- edit-words: the happy path -------------------------------------------------------


def test_edit_rewrites_the_plan_and_the_unposted_first_comments(world, tmp_path, capsys):
    reel = _pending(world, tmp_path, capsys)
    new = _words(
        reel,
        facebook_description="Fb words #one",
        instagram_caption="Ig words #two\n\nlink in our bio.",
        youtube_title="A new title",
        youtube_description="YT words\n\nRead the full day: "
        + reel["journal_link"]
        + "\n\n#Shorts",
        youtube_tags=["one", "two"],
        first_comments={"facebook": "fb c", "instagram": "ig c", "youtube": "yt c"},
    )
    before = {r["platform"]: r["plan_hash"] for r in world.rows()}
    code, out = _edit(world, tmp_path, capsys, reel, new)
    assert code == 0 and out["ok"] is True and out["project"] == PROJECT
    assert out["schema"] == "gms.day_reel_edit_words/v1"
    assert out["words_digest"] == day_reel_words.words_digest(new) != reel["words_digest"]
    assert set(out["changed"]) == set(day_reel_words.WORD_FIELDS) | {"first_comments"}
    short = _plan_short(world)  # load_publish_plan accepts it
    assert short.payloads.youtube.title == "A new title"
    assert list(short.payloads.youtube.tags) == ["one", "two"]
    assert short.payloads.facebook.description == "Fb words #one"
    assert short.payloads.instagram.caption.startswith("Ig words #two")
    assert _raw_short(world)["first_comment_by_platform"] == new["first_comments"]
    rows = world.rows()
    assert {r["platform"]: r["first_comment_text"] for r in rows} == new["first_comments"]
    assert {r["platform"]: r["plan_hash"] for r in rows} == before
    audit = world.conn.execute(
        "SELECT * FROM response_log WHERE action='day_reel_edit_words'"
    ).fetchall()
    assert len(audit) == 1 and PROJECT in audit[0]["reason"]
    # pending now shows the edited words and the new digest
    again = _pending(world, tmp_path, capsys)
    assert again["words_digest"] == out["words_digest"] and again["youtube_title"] == "A new title"


def test_an_edit_that_changes_nothing_succeeds_with_no_changes(world, tmp_path, capsys):
    reel = _pending(world, tmp_path, capsys)
    code, out = _edit(world, tmp_path, capsys, reel, _words(reel))
    assert code == 0 and out["changed"] == [] and out["words_digest"] == reel["words_digest"]


# --- edit-words: refusals write nothing -------------------------------------------------


def _refused(world, tmp_path, capsys, reel, words, code_name, **kw):
    sidecar = world.rows()[0]["sidecar_path"]
    plan_before = open(sidecar, encoding="utf-8").read()
    comments = [r["first_comment_text"] for r in world.rows()]
    code, out = _edit(world, tmp_path, capsys, reel, words, **kw)
    assert code == 2 and out["ok"] is False and out["refused"] == code_name, out
    assert open(sidecar, encoding="utf-8").read() == plan_before
    assert [r["first_comment_text"] for r in world.rows()] == comments
    assert (
        world.conn.execute(
            "SELECT COUNT(*) FROM response_log WHERE action='day_reel_edit_words'"
        ).fetchone()[0]
        == 0
    )
    return out


def test_refused_when_the_owner_saw_other_words(world, tmp_path, capsys):
    reel = _pending(world, tmp_path, capsys)
    _refused(world, tmp_path, capsys, reel, _words(reel, youtube_title="x"),
             "words_changed", digest="0" * 64)  # fmt: skip


def test_refused_when_the_render_is_not_the_one_shown(world, tmp_path, capsys):
    reel = _pending(world, tmp_path, capsys)
    _refused(world, tmp_path, capsys, reel, _words(reel, youtube_title="x"),
             "media_changed", sha="f" * 64)  # fmt: skip


def test_refused_once_approved_and_says_edit_before_approve(world, tmp_path, capsys):
    reel = _pending(world, tmp_path, capsys)
    world.approve()
    out = _refused(world, tmp_path, capsys, reel, _words(reel, youtube_title="x"), "approved")
    assert "before" in out["reason"] and "Approve" in out["reason"]


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE deliveries SET status='published' WHERE platform='facebook'",
        "UPDATE deliveries SET lease_owner='w', lease_expires_at='2999-01-01T00:00:00+00:00' "
        "WHERE platform='youtube'",
        "UPDATE deliveries SET first_comment_posted_at='2026-11-26T08:00:00+00:00' "
        "WHERE platform='facebook'",
    ],
)
def test_refused_when_a_delivery_is_leased_started_or_posted(world, tmp_path, capsys, sql):
    reel = _pending(world, tmp_path, capsys)
    world.conn.execute(sql)
    world.conn.commit()
    _refused(world, tmp_path, capsys, reel, _words(reel, youtube_title="x"), "in_flight")


@pytest.mark.parametrize(
    "over",
    [
        {"youtube_title": "t" * 101},
        {"youtube_title": "has <angle> brackets"},
        {"youtube_title": "  "},
        {"youtube_tags": ["a" * 200, "b" * 200, "c" * 100]},
        {"instagram_caption": "i" * 2201},
        {"instagram_caption": "#a #b #c #d #e #f"},
        {"facebook_description": ""},
        {
            "first_comments": {"facebook": "x", "instagram": "#a", "youtube": "y"},
            "instagram_caption": "#b #c #d #e #f",
        },
    ],
)
def test_refused_when_a_platform_limit_is_broken(world, tmp_path, capsys, over):
    reel = _pending(world, tmp_path, capsys)
    _refused(world, tmp_path, capsys, reel, _words(reel, **over), "invalid")


def test_refused_for_a_words_file_with_missing_or_unknown_fields(world, tmp_path, capsys):
    reel = _pending(world, tmp_path, capsys)
    words = _words(reel)
    del words["youtube_title"]
    _refused(world, tmp_path, capsys, reel, words, "invalid")
    _refused(world, tmp_path, capsys, reel, {**_words(reel), "extra": "x"}, "invalid")


def test_the_instagram_cap_counts_the_caption_and_the_first_comment(world, tmp_path, capsys):
    reel = _pending(world, tmp_path, capsys)
    ok = _words(reel, instagram_caption="#a #b #c", first_comments={
        **reel["first_comments"], "instagram": "more #d #e"})  # fmt: skip
    code, out = _edit(world, tmp_path, capsys, reel, ok)
    assert code == 0, out


# --- a re-render never overwrites edited words ------------------------------------------


def test_a_rerender_of_an_edited_reel_is_refused_and_keeps_the_edit(tmp_path, capsys):
    w = World(tmp_path)
    try:
        reel = _pending(w, tmp_path, capsys)
        code, _ = _edit(w, tmp_path, capsys, reel, _words(reel, youtube_title="Mine"))
        assert code == 0
        sidecar = w.rows()[0]["sidecar_path"]
        kept = open(sidecar, encoding="utf-8").read()
    finally:
        w.conn.close()
    [outcome] = _rerender(tmp_path, FakeDrive({"day10.json": _request()}))
    assert outcome.state == "refused" and "edited" in outcome.reason
    assert "iscard the reel" in outcome.reason
    assert open(sidecar, encoding="utf-8").read() == kept


# --- Instagram's first comment points at the bio link ------------------------------------


def test_the_instagram_comment_has_no_link_and_no_hashtag_and_the_cap_still_holds(world):
    ig = next(r for r in world.rows() if r["platform"] == "instagram")
    assert ig["first_comment_text"] == "Wed 25 Nov 2026 in full: link in our bio."
    assert "http" not in ig["first_comment_text"] and "#" not in ig["first_comment_text"]
    raw = _raw_short(world)
    caption = raw["payloads"]["instagram"]["caption"]
    from gomoveshift.instagram_hashtags import (
        INSTAGRAM_MAX_HASHTAGS,
        assert_instagram_hashtags_within_cap,
        instagram_hashtags_in,
    )

    assert len(instagram_hashtags_in(caption)) <= INSTAGRAM_MAX_HASHTAGS
    # a full five-tag caption still posts with the comment: the comment adds none
    five = " ".join(f"#t{i}" for i in range(INSTAGRAM_MAX_HASHTAGS))
    assert_instagram_hashtags_within_cap(five, ig["first_comment_text"])


# --- a held or handed-over-again reel keeps the owner's words ------------------------------


def _edited_photo_reel(tmp_path):
    """A photo reel rendered and queued, its words edited, its ledger forgotten (held)."""
    from gomoveshift.publishing.queue import open_queue_db
    from tests.test_day_reel_rerun_reuse import _drop, _forget_ledger, _pass

    inbox, _plan = _drop(tmp_path)
    rendered, privacy_calls = [], []
    _pass(tmp_path, inbox, rendered, privacy_calls)
    conn = open_queue_db(tmp_path / "queue")
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM deliveries ORDER BY id")]
        project, sidecar = rows[0]["project_name"], rows[0]["sidecar_path"]
        words = day_reel_words.read_words(rows[0])
        sha = day_reel_gate.render_sha256(rows[0])
        edited = {**words, "youtube_title": "Mine"}
        day_reel_words.edit_words(
            conn, project, media_sha256=sha, shown_digest=day_reel_words.words_digest(words),
            words=edited, now="2026-11-25T23:30:00+00:00",
        )  # fmt: skip
        pending = len(day_reel_gate.pending(conn, now="2026-11-26T00:00:00+00:00"))
    finally:
        conn.close()
    _forget_ledger(tmp_path)
    return inbox, rendered, privacy_calls, sidecar, project, pending


def _ledger_states(tmp_path):
    return [
        json.loads(p.read_text())["state"] for p in (tmp_path / "state" / "requests").glob("*.json")
    ]


def test_an_edited_reel_run_again_with_the_same_inputs_is_left_alone(tmp_path):
    from tests.test_day_reel_rerun_reuse import _pass

    inbox, rendered, calls, sidecar, project, pending = _edited_photo_reel(tmp_path)
    kept = open(sidecar, encoding="utf-8").read()
    outcomes, _ = _pass(tmp_path, inbox, rendered, calls)
    assert outcomes[0].state != "refused", outcomes
    assert len(rendered) == 1 and len(calls) == 1  # nothing rendered again
    assert open(sidecar, encoding="utf-8").read() == kept
    assert json.loads(kept)["shorts"][0]["payloads"]["youtube"]["title"] == "Mine"
    assert "refused" not in _ledger_states(tmp_path)
    from gomoveshift.publishing.queue import open_queue_db

    conn = open_queue_db(tmp_path / "queue")
    try:
        assert len(day_reel_gate.pending(conn, now="2026-11-26T00:00:00+00:00")) == pending == 1
        assert {r["status"] for r in conn.execute("SELECT status FROM deliveries")} == {"queued"}
    finally:
        conn.close()


def test_an_edited_reel_run_again_with_changed_inputs_is_refused_and_keeps_its_plan(tmp_path):
    from tests.test_day_reel_rerun_reuse import _pass

    inbox, rendered, calls, sidecar, project, _ = _edited_photo_reel(tmp_path)
    kept = open(sidecar, encoding="utf-8").read()
    outcomes, _ = _pass(tmp_path, inbox, rendered, calls, place="County Kerry")
    assert outcomes[0].state == "refused" and "iscard the reel" in outcomes[0].reason
    assert open(sidecar, encoding="utf-8").read() == kept
    assert len(calls) == 1  # the privacy render never ran


# --- the poster's final-text review, run at edit time ---------------------------------


def _give_region(world, region="County Cork"):
    path = world.rows()[0]["sidecar_path"]
    raw = json.loads(open(path, encoding="utf-8").read())
    raw["shorts"][0]["sampled_regions"] = [region]
    open(path, "w", encoding="utf-8").write(json.dumps(raw, sort_keys=True, indent=2) + "\n")
    return open(path, encoding="utf-8").read()


def test_a_reel_with_a_region_refuses_youtube_words_the_final_text_review_refuses(
    world, tmp_path, capsys, monkeypatch
):
    from gomoveshift.publishing import youtube_adapter

    seen = []

    def review(record):  # the review the poster runs, fed the edited record
        seen.append((list(record.sampled_regions), record.payloads.youtube.title))
        if "Cork" not in record.payloads.youtube.title:
            return "the title names no place this clip's GPS measured"
        return None

    monkeypatch.setattr(youtube_adapter, "short_review_refusal", review)
    reel = _pending(world, tmp_path, capsys)
    before = _give_region(world)
    code, out = _edit(world, tmp_path, capsys, reel, _words(reel, youtube_title="A fine day"))
    assert code == 2 and out["ok"] is False and out["refused"] == "invalid"
    assert "names no place" in out["reason"]
    assert seen == [(["County Cork"], "A fine day")]
    assert open(world.rows()[0]["sidecar_path"], encoding="utf-8").read() == before
    assert not list(world.conn.execute("SELECT 1 FROM day_reel_word_edits"))
    code, out = _edit(world, tmp_path, capsys, reel, _words(reel, youtube_title="Cork in full"))
    assert code == 0 and out["ok"] is True  # the same review agrees: the edit lands


def test_a_gps_less_reel_has_no_final_text_review_to_fail(world, tmp_path, capsys):
    reel = _pending(world, tmp_path, capsys)
    assert not _raw_short(world).get("sampled_regions")
    code, out = _edit(world, tmp_path, capsys, reel, _words(reel, youtube_title="A fine day"))
    assert code == 0 and out["ok"] is True
    assert _plan_short(world).payloads.youtube.title == "A fine day"
