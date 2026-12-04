"""The operator's hold stops every publish path (R30, 2026-12-03).

Before: only ``health heal`` and ``health backlog`` honoured ``no-auto-resume``; the dispatch
queue, YouTube inserts, Phase D, day reels and the website push all went out under a hold, and
Galley Head's long-forms could have gone up twice. Now every gate asks ``publish_hold``.

Two guards keep it that way:

* ``PUBLISH_GATES``: each gate's body calls ``publish_hold`` or ``refuse_if_held`` (AST).
* ``SINKS``: every module holding an irreversible publish call (a YouTube ``videos().insert``,
  a Meta ``video_reels`` / ``media_publish`` / ``photos`` / ``feed`` post, a TikTok
  ``publish/.../init``, a ``git push``) is registered here with the gate in front of it. A new
  module with such a call fails until it is routed through a gate and registered.

Changes to posts already live are held too (2026-12-04): the first-comment drains and their
stale-comment corrections, Facebook caption edits, YouTube title syncs (``tools/retitle_apply``)
and library hygiene. ``LIVE_EDIT_GATES`` and ``LIVE_EDIT_SITES`` guard them the same way: every
module (package or ``tools/``) holding a live-edit call is registered with the gate in front of it.
"""

from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from gomoveshift import operator_hold as ph

PKG = Path(__file__).resolve().parents[1] / "gomoveshift"
HOLD_CALLS = {"publish_hold", "refuse_if_held"}

#: (module, function qualname) -> what it gates. Each must call ``publish_hold``/``refuse_if_held``.
PUBLISH_GATES = {
    ("publishing/dispatch.py", "drain_queue"): "every queued social post: YouTube Shorts, "
    "Facebook and Instagram reels and photos, TikTok direct posts, day reels' deliveries",
    ("pipeline/drive_phases/youtube_uploader.py", "YouTubeUploader.upload_video"): "every "
    "YouTube videos.insert (global hold)",
    ("pipeline/drive_phases/external_systems_coordinator.py", "_upload_lfs_to_youtube"): "Phase "
    "D long-form and superlong uploads (drive and global hold)",
    ("pipeline/journal_git_ops.py", "commit_paths"): "the website push (publish-journal)",
    ("publishing/day_reels.py", "process_requests"): "day reels from Drive (global hold)",
    ("health/publish.py", "run_publish"): "health publish (its own drive's recipe hold)",
    ("cli/handlers/dispatch_queue.py", "_post_reel_stories"): "each published day reel's "
    "Facebook and Instagram story (global hold)",
}
#: Gates whose check is in an open PR, not yet on the base branch: verified once present.
PENDING = {("health/publish.py", "run_publish"): "framegrade PR #763 (resume.is_held)"}

#: Module -> the gate every publish from it passes through.
SINKS = {
    "pipeline/drive_phases/youtube_uploader.py": "YouTubeUploader.upload_video itself",
    "publishing/facebook_adapter.py": "drain_queue (adapters are built only for its handlers)",
    "publishing/instagram_adapter.py": "drain_queue",
    "publishing/instagram_photo_client.py": "drain_queue",
    "publishing/photo_graph_client.py": "drain_queue",
    "publishing/facebook_photo_client.py": "drain_queue",
    "publishing/tiktok_adapter.py": "drain_queue (pack mode writes files for the owner; no post)",
    "pipeline/journal_git_ops.py": "commit_paths itself",
    "tracking/collector.py": "none needed: reads the Page's reels (GET), posts nothing",
    "publishing/meta_story_clients.py": "_post_reel_stories here; media-bridge's story pass asks "
    "its own operator hold before any story",
}

_META_SEGMENTS = {
    "/video_reels",
    "/media_publish",
    "/photos",
    "/feed",
    "/photo_stories",
    "/video_stories",
}


def _tree(rel: str) -> ast.Module:
    return ast.parse((PKG / rel).read_text(encoding="utf-8"))


def _function(tree: ast.Module, qualname: str):
    node = tree
    for part in qualname.split("."):
        node = next(
            n
            for n in ast.iter_child_nodes(node)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and n.name == part
        )
    return node


def _calls(node) -> set:
    names = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            names.add(f.id if isinstance(f, ast.Name) else getattr(f, "attr", None))
    return names


@pytest.mark.parametrize("gate", sorted(PUBLISH_GATES), ids=lambda g: f"{g[0]}::{g[1]}")
def test_every_publish_gate_asks_the_operator_hold(gate):
    rel, qualname = gate
    called = _calls(_function(_tree(rel), qualname))
    if gate in PENDING and not (called & (HOLD_CALLS | {"is_held"})):
        pytest.skip(f"{rel}::{qualname}: its hold check is in {PENDING[gate]}")
    ok = HOLD_CALLS | ({"is_held"} if gate in PENDING else set())
    assert called & ok, f"{rel}::{qualname} publishes ({PUBLISH_GATES[gate]}) without a hold check"


def _sinks(tree: ast.Module) -> list:
    found = []
    for n in ast.walk(tree):
        if (
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "insert"
        ):
            inner = n.func.value
            if isinstance(inner, ast.Call) and getattr(inner.func, "attr", None) == "videos":
                found.append(f"videos().insert line {n.lineno}")
        if isinstance(n, ast.JoinedStr):
            for part in n.values:
                if isinstance(part, ast.Constant) and part.value in _META_SEGMENTS:
                    found.append(f"Graph {part.value} line {n.lineno}")
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            if "/post/publish/" in n.value and n.value.rstrip("/").endswith("/init"):
                found.append(f"TikTok {n.value} line {n.lineno}")
        if isinstance(n, ast.List) and len(n.elts) >= 2:
            words = [e.value for e in n.elts if isinstance(e, ast.Constant)]
            if words[:1] == ["git"] and "push" in words:
                found.append(f"git push line {n.lineno}")
    return found


def test_every_module_that_can_publish_is_registered_behind_a_gate():
    found = {}
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(PKG).as_posix()
        hits = _sinks(ast.parse(path.read_text(encoding="utf-8")))
        if hits:
            found[rel] = hits
    unregistered = {k: v for k, v in found.items() if k not in SINKS}
    assert not unregistered, (
        f"new publish call(s) outside a registered module: {unregistered}. Route them through "
        "a gate that asks publish_hold, then register the module in SINKS."
    )
    assert not set(SINKS) - set(found), f"stale SINKS entries: {set(SINKS) - set(found)}"


#: The objects that post to Meta/TikTok/YouTube Shorts -> where they may be built, and why that
#: is behind a gate. A new call site fails until it is classified here.
PUBLISHERS = {
    "FacebookReelsAdapter", "InstagramReelsAdapter", "FacebookShortsAdapter",
    "InstagramShortsAdapter", "MetaPhotoGraphClient", "FacebookPagePhotoClient",
    "InstagramPhotoClient", "YouTubeShortsAdapter", "init_direct_post", "upload_video_chunks",
}  # fmt: skip
PUBLISHER_SITES = {
    "cli/handlers/dispatch_queue.py": "drain_queue's handlers, its read-only reconcilers, and "
    "the first-comment drains (comments on posts already live)",
    "publishing/handlers.py": "drain_queue's TikTok handler",
    "publishing/facebook_caption_edit.py": "edits a live post's caption; posts nothing new",
    "cli/handlers/queue_recover.py": "a read-only recovery graph",
    "publishing/day_reel_live.py": (
        "drain_queue's day-reel already-live read (lists recent posts; posts nothing), "
        "asked only past the operator hold and the reel gate"
    ),
}


def test_publishing_clients_are_built_only_behind_a_gate():
    sites = {}
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(PKG).as_posix()
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call):
                f = n.func
                name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", None)
                if name in PUBLISHERS:
                    sites.setdefault(rel, []).append(f"{name} line {n.lineno}")
    unknown = {k: v for k, v in sites.items() if k not in PUBLISHER_SITES}
    assert not unknown, f"a publishing client is built outside a gated site: {unknown}"


REPO = PKG.parent
LIVE_HOLD_CALLS = HOLD_CALLS | {"hold_lookup"}

#: (repo path, function qualname) -> the live edit it gates. Each must ask the operator hold.
LIVE_EDIT_GATES = {
    ("gomoveshift/publishing/youtube_comments.py", "drain_first_comments"): "YouTube first "
    "comments (global hold: nothing; a held drive's rows wait)",
    ("gomoveshift/publishing/meta_comments.py", "drain_meta_first_comments"): "Facebook and "
    "Instagram first comments",
    ("gomoveshift/publishing/first_comment_stale.py", "run_corrections"): "edits and deletes of "
    "stale first comments already live",
    ("gomoveshift/publishing/facebook_caption_edit.py", "edit_facebook_caption"): "a live "
    "Facebook reel's caption",
    ("gomoveshift/cli/handlers/library_hygiene.py", "_set_private"): "making live Shorts private",
    ("gomoveshift/cli/handlers/library_hygiene.py", "_undo"): "restoring their prior privacy",
    ("tools/retitle_apply.py", "_push_verified"): "every YouTube title/description sync "
    "(apply and revert)",
    ("gomoveshift/pipeline/drive_phases/lf_schedule_guard.py", "enforce_scheduled"): "the "
    "publishAt of a private scheduled long-form (Phase D's read-back and health rule 18)",
    ("gomoveshift/pipeline/replace_scheduled.py", "advance"): "a replace's old delete, the new "
    "upload's publishAt and its playlist",
}

#: Repo path -> why each live-edit call in it is behind a gate. A new module with a live-edit
#: call fails until it is routed through a gate above and registered here.
LIVE_EDIT_SITES = {
    "gomoveshift/publishing/youtube_comments.py": "drain_first_comments / run_corrections",
    "gomoveshift/publishing/meta_comments.py": "drain_meta_first_comments",
    "gomoveshift/publishing/facebook_caption_edit.py": "edit_facebook_caption",
    "gomoveshift/cli/handlers/library_hygiene.py": "_set_private and _undo, per video",
    "tools/retitle_apply.py": "_push_verified",
    "gomoveshift/pipeline/drive_phases/youtube_uploader.py": "update_privacy's own body: each "
    "caller is registered here",
    "gomoveshift/pipeline/drive_phases/lf_schedule_guard.py": "enforce_scheduled: its one "
    "update_privacy, after the hold check",
    "gomoveshift/pipeline/replace_scheduled.py": "advance: held before any YouTube write",
}

_EDIT_ATTRS = {"update_privacy", "update_description", "post_comment", "edit_comment",
               "delete_comment"}  # fmt: skip
_EDIT_CHAINS = {("videos", "update"), ("commentThreads", "insert"), ("comments", "update"),
                ("comments", "delete")}  # fmt: skip


def _live_edits(tree: ast.Module) -> list:
    found = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
            inner = n.func.value
            if n.func.attr in _EDIT_ATTRS:
                found.append(f"{n.func.attr} line {n.lineno}")
            elif (
                isinstance(inner, ast.Call)
                and (
                    getattr(inner.func, "attr", None),
                    n.func.attr,
                )
                in _EDIT_CHAINS
            ):
                found.append(f"{inner.func.attr}().{n.func.attr} line {n.lineno}")
    return found


@pytest.mark.parametrize("gate", sorted(LIVE_EDIT_GATES), ids=lambda g: f"{g[0]}::{g[1]}")
def test_every_live_edit_gate_asks_the_operator_hold(gate):
    rel, qualname = gate
    tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
    called = _calls(_function(tree, qualname))
    assert called & LIVE_HOLD_CALLS, (
        f"{rel}::{qualname} changes a live post ({LIVE_EDIT_GATES[gate]}) without a hold check"
    )


def test_every_module_that_edits_a_live_post_is_registered_behind_a_gate():
    found = {}
    for base in ("gomoveshift", "tools"):
        for path in sorted((REPO / base).rglob("*.py")):
            rel = path.relative_to(REPO).as_posix()
            if "/tests/" in rel:
                continue
            hits = _live_edits(ast.parse(path.read_text(encoding="utf-8")))
            if hits:
                found[rel] = hits
    unregistered = {k: v for k, v in found.items() if k not in LIVE_EDIT_SITES}
    assert not unregistered, (
        f"new live-edit call(s) outside a registered module: {unregistered}. Route them through "
        "a gate that asks the operator hold (LIVE_EDIT_GATES), then register the module in "
        "LIVE_EDIT_SITES."
    )
    stale = set(LIVE_EDIT_SITES) - set(found)
    assert not stale, f"stale LIVE_EDIT_SITES entries: {stale}"


# --- the shared check ---------------------------------------------------------------------------


@pytest.fixture
def homes(tmp_path, monkeypatch):
    monkeypatch.setenv("GMS_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("GMS_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("GMS_INTERMEDIATE_DIR", raising=False)
    monkeypatch.delenv(ph.STAGES_ROOT_ENV, raising=False)
    return tmp_path


def _drive_hold(root: Path, *parts: str) -> Path:
    marker = root.joinpath(*parts, "_stages", "no-auto-resume")
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("receipts first\n")
    return marker


def test_publish_hold_reads_the_global_file_and_each_drives_own_hold(homes, monkeypatch):
    stages = homes / "stages"
    assert ph.publish_hold("galley", stages_root=stages) is None
    marker = _drive_hold(stages, "galley", "galley")  # health backlog's layout
    assert ph.publish_hold("galley", stages_root=stages) == f"operator hold: {marker}"
    assert ph.publish_hold("other", stages_root=stages) is None
    assert ph.publish_hold("galley") is None  # no root names it
    monkeypatch.setenv(ph.STAGES_ROOT_ENV, str(stages))
    assert ph.publish_hold("galley")  # the cron's env names the root
    _drive_hold(homes / "stages" / "_superseded", "galley")
    (homes / "cfg").mkdir()
    (homes / "cfg" / ph.GLOBAL_HOLD_NAME).write_text("stop\n")
    assert ph.publish_hold() == f"operator hold: {homes / 'cfg' / ph.GLOBAL_HOLD_NAME}"
    assert ph.publish_hold("anything").startswith("operator hold:")
    with pytest.raises(ph.PublishHeldError):
        ph.refuse_if_held()


def test_a_superseded_run_holds_nothing(homes):
    _drive_hold(homes / "stages" / "_superseded", "galley")
    assert ph.publish_hold("galley", stages_root=homes / "stages") is None


def test_the_per_drive_hold_is_the_same_file_heal_honours():
    from gomoveshift.health import resume

    assert resume.HOLD_NAME == "no-auto-resume"


# --- each gate ----------------------------------------------------------------------------------


def test_drain_queue_leaves_a_held_drives_rows_queued_and_drains_the_rest(homes, monkeypatch):
    from gomoveshift.publishing.dispatch import drain_queue
    from gomoveshift.publishing.queue import enqueue, open_queue_db

    stages = homes / "stages"
    monkeypatch.setenv(ph.STAGES_ROOT_ENV, str(stages))
    _drive_hold(stages, "galley", "galley")
    conn = open_queue_db(homes / "seo")
    held = enqueue(conn, "galley", 0, "instagram", "hash-a")
    free = enqueue(conn, "kinsale", 0, "facebook", "hash-b")
    sent = []
    result = drain_queue(
        conn, {"instagram": sent.append, "facebook": sent.append},
        now="2026-08-23T00:00:00+00:00", incidents_dir=homes / "inc",
    )  # fmt: skip
    assert result.held_operator == 1 and [r["id"] for r in sent] == [free]
    row = conn.execute(
        "SELECT status, attempt_count FROM deliveries WHERE id=?", (held,)
    ).fetchone()
    assert tuple(row) == ("queued", 0)
    assert any("operator hold" in e for e in result.errors)


def test_drain_queue_holds_every_row_under_the_global_hold(homes):
    from gomoveshift.publishing.dispatch import drain_queue
    from gomoveshift.publishing.queue import enqueue, open_queue_db

    (homes / "cfg").mkdir()
    (homes / "cfg" / ph.GLOBAL_HOLD_NAME).write_text("stop\n")
    conn = open_queue_db(homes / "seo")
    enqueue(conn, "kinsale", 0, "facebook", "hash-b")
    result = drain_queue(
        conn, {"facebook": MagicMock(side_effect=AssertionError("posted under a hold"))},
        now="2026-08-23T00:00:00+00:00", incidents_dir=homes / "inc",
    )  # fmt: skip
    assert result.held_operator == 1 and result.attempted == 0


def test_a_hold_met_inside_a_handler_is_a_hold_not_a_failure_or_an_attempt(homes):
    """The hold appeared after the drain's own check (the YouTube adapter's insert refused):
    no attempt is charged, nothing is counted failed or retried, the row stays queued."""
    from gomoveshift.publishing.dispatch import drain_queue
    from gomoveshift.publishing.queue import enqueue, open_queue_db

    conn = open_queue_db(homes / "seo")
    row_id = enqueue(conn, "kinsale", 0, "youtube", "hash-y")
    result = drain_queue(
        conn, {"youtube": MagicMock(side_effect=ph.PublishHeldError("operator hold: x"))},
        now="2026-08-23T00:00:00+00:00", incidents_dir=homes / "inc",
    )  # fmt: skip
    assert (result.held_operator, result.attempted, result.retried) == (1, 0, 0)
    assert result.failed_permanent == 0
    row = conn.execute(
        "SELECT status, attempt_count, lease_owner, error_class FROM deliveries WHERE id=?",
        (row_id,),
    ).fetchone()
    assert tuple(row) == ("queued", 0, None, None)


def test_a_youtube_insert_is_refused_under_the_global_hold(homes, tmp_path, monkeypatch):
    from unittest.mock import patch

    from gomoveshift.pipeline.drive_phases import youtube_uploader as yu

    monkeypatch.setattr(yu, "FINAL_TEXT_BIND_ON", True)
    service = MagicMock()
    up = yu.YouTubeUploader(credentials_dir=tmp_path / "creds")
    up._service = service
    video = tmp_path / "lf_01.mp4"
    video.write_bytes(b"\x00\x00\x00\x20ftypiso5")
    (homes / "cfg").mkdir()
    (homes / "cfg" / ph.GLOBAL_HOLD_NAME).write_text("stop\n")
    with patch.object(yu, "MediaFileUpload", return_value=MagicMock()):
        with pytest.raises(ph.PublishHeldError):
            up.upload_video(video, title="t", description="d", tags=[])
    service.videos.return_value.insert.assert_not_called()


def test_phase_d_refuses_a_held_drive_before_any_upload(homes, tmp_path):
    from gomoveshift.pipeline.drive_phases import external_systems_coordinator as esc

    stages = tmp_path / "out" / "_stages"
    stages.mkdir(parents=True)
    (stages / "no-auto-resume").write_text("receipts first\n")
    with pytest.raises(ph.PublishHeldError, match="no-auto-resume"):
        esc._upload_lfs_to_youtube(
            drive_plan=SimpleNamespace(regular_lfs=[]), regular_lf_paths=[], metadata_per_lf={},
            drive_schedule=None, youtube_uploads={}, state=SimpleNamespace(stages_base=str(stages)),
            output_base=tmp_path / "out", config=MagicMock(), save_state=lambda s: None,
            skip_youtube_upload=False, youtube_upload_enabled=True, project_base="galley",
        )  # fmt: skip


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def test_the_website_push_is_held_and_the_commit_kept(homes, tmp_path):
    from gomoveshift.pipeline.journal_git_ops import GitOpError, commit_paths

    origin, repo = tmp_path / "origin.git", tmp_path / "site"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True)
    for k, v in (("user.email", "t@example.invalid"), ("user.name", "t")):
        _git(repo, "config", k, v)
    page = repo / "day.md"
    page.write_text("day 1\n")
    (homes / "cfg").mkdir()
    (homes / "cfg" / ph.GLOBAL_HOLD_NAME).write_text("stop\n")
    with pytest.raises(GitOpError, match="did not push: operator hold"):
        commit_paths(repo, [page], "journey", push=True)
    assert _git(repo, "log", "--oneline", "-1")  # committed locally
    assert (
        subprocess.run(
            ["git", "-C", str(origin), "rev-parse", "--verify", "-q", "HEAD"], capture_output=True
        ).returncode
        != 0
    )  # nothing reached the remote


def _site(tmp_path):
    origin, repo = tmp_path / "origin.git", tmp_path / "site"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True)
    for k, v in (("user.email", "t@example.invalid"), ("user.name", "t")):
        _git(repo, "config", k, v)
    return origin, repo


def _remote_head(origin: Path) -> str:
    out = subprocess.run(
        ["git", "-C", str(origin), "rev-parse", "--verify", "-q", "HEAD"],
        capture_output=True, text=True,
    )  # fmt: skip
    return out.stdout.strip()


def test_a_held_website_commit_goes_out_on_the_next_run_once_the_hold_clears(
    homes, tmp_path, monkeypatch
):
    """Before: the kept commit went out only with the next commit that had a diff -- a run with
    nothing new left it local for good. Now the next run pushes it, new diff or not."""
    from gomoveshift.pipeline.journal_git_ops import (
        GitOpError,
        commit_paths,
        held_push_repos,
        push_held_commits,
    )

    monkeypatch.setenv("GMS_DATA_HOME", str(tmp_path / "data"))
    origin, repo = _site(tmp_path)
    page = repo / "day.md"
    page.write_text("day 1\n")
    (homes / "cfg").mkdir()
    hold = homes / "cfg" / ph.GLOBAL_HOLD_NAME
    hold.write_text("stop\n")
    with pytest.raises(GitOpError, match="operator hold"):
        commit_paths(repo, [page], "journey", push=True)
    assert held_push_repos() == [repo] and _remote_head(origin) == ""
    with pytest.raises(GitOpError, match="not pushed: operator hold"):
        push_held_commits()  # still held: still local, still remembered, still loud
    hold.unlink()

    # The same file, unchanged: no new commit, and the held one goes out.
    result = commit_paths(repo, [page], "journey", push=True)
    assert result.commit_sha is None and result.pushed
    assert _remote_head(origin) == _git(repo, "rev-parse", "HEAD")
    assert held_push_repos() == []


def test_a_run_with_nothing_to_write_still_pushes_a_held_commit(homes, tmp_path, monkeypatch):
    from gomoveshift.pipeline.journal_git_ops import GitOpError, commit_paths, push_held_commits

    monkeypatch.setenv("GMS_DATA_HOME", str(tmp_path / "data"))
    origin, repo = _site(tmp_path)
    page = repo / "day.md"
    page.write_text("day 1\n")
    (homes / "cfg").mkdir()
    (homes / "cfg" / ph.GLOBAL_HOLD_NAME).write_text("stop\n")
    with pytest.raises(GitOpError):
        commit_paths(repo, [page], "journey", push=True)
    (homes / "cfg" / ph.GLOBAL_HOLD_NAME).unlink()
    assert push_held_commits() == [f"Pushed 1 held commit(s) in {repo}"]
    assert _remote_head(origin) == _git(repo, "rev-parse", "HEAD")


def test_publish_journal_pushes_held_commits_on_every_auto_push_run():
    replay = _function(_tree("cli/handlers/publish_journal.py"), "run_replay_pending")
    assert "push_held_commits" in _calls(replay), "the replay sweep forgets held website commits"


def test_day_reels_take_no_new_request_under_the_global_hold(homes, tmp_path):
    from gomoveshift.publishing import day_reels

    class Inbox:
        def list_requests(self):
            return ["day10.json"]

        def read_request(self, name):
            raise AssertionError("read under a hold")

    (homes / "cfg").mkdir()
    (homes / "cfg" / ph.GLOBAL_HOLD_NAME).write_text("stop\n")
    (out,) = day_reels.process_requests(
        Inbox(), state_dir=tmp_path / "state", storage_path=tmp_path / "seo", apply=True,
        now_utc="2026-11-25T23:00:00+00:00",
    )  # fmt: skip
    assert out.state == "held" and "operator hold" in out.reason


# --- changes to posts already live ---------------------------------------------------------------

_PUB_AT = "2026-08-23T00:00:00+00:00"
_LATER = "2026-08-23T00:06:00+00:00"


def _global_hold(homes: Path) -> None:
    (homes / "cfg").mkdir(exist_ok=True)
    (homes / "cfg" / ph.GLOBAL_HOLD_NAME).write_text("stop\n")


def _published_with_comment(conn, project, index, platform):
    from gomoveshift.publishing.queue import PUBLISHED_AT_PLATFORM_CONFIRMED as PLATFORM
    from gomoveshift.publishing.queue import enqueue, transition

    delivery_id = enqueue(
        conn, project, index, platform, f"hash-{project}-{index}", first_comment_text="hello"
    )
    assert transition(
        conn, delivery_id, "queued", "published", platform_upload_id=f"up-{index}",
        platform_post_id=f"post-{index}", published_at_source=PLATFORM,
    )  # fmt: skip
    conn.execute("UPDATE deliveries SET published_at=? WHERE id=?", (_PUB_AT, delivery_id))
    conn.commit()
    return delivery_id


def _posted(conn, delivery_id):
    row = conn.execute(
        "SELECT first_comment_posted_at FROM deliveries WHERE id=?", (delivery_id,)
    ).fetchone()
    return row[0] is not None


def test_youtube_first_comments_post_nothing_under_the_global_hold(homes):
    from gomoveshift.publishing.queue import open_queue_db
    from gomoveshift.publishing.youtube_comments import drain_first_comments

    _global_hold(homes)
    conn = open_queue_db(homes / "seo")
    row = _published_with_comment(conn, "kinsale", 1, "youtube")
    built = []
    result = drain_first_comments(conn, service_factory=lambda: built.append(1), now=_LATER)
    assert result.hold.startswith("operator hold:") and built == [] and not _posted(conn, row)
    assert any("held" in e for e in result.errors)


def test_youtube_first_comments_skip_a_held_drive_and_count_it(homes, monkeypatch):
    from gomoveshift.publishing.queue import open_queue_db
    from gomoveshift.publishing.youtube_comments import drain_first_comments

    stages = homes / "stages"
    monkeypatch.setenv(ph.STAGES_ROOT_ENV, str(stages))
    _drive_hold(stages, "galley", "galley")
    conn = open_queue_db(homes / "seo")
    row = _published_with_comment(conn, "galley", 1, "youtube")
    service = MagicMock()
    result = drain_first_comments(conn, service_factory=lambda: service, now=_LATER)
    assert result.held == 1 and result.posted == 0 and result.failed == 0
    assert service.method_calls == [] and not _posted(conn, row)


def test_meta_first_comments_post_nothing_under_either_hold(homes, monkeypatch):
    from gomoveshift.publishing.meta_comments import drain_meta_first_comments
    from gomoveshift.publishing.queue import open_queue_db

    stages = homes / "stages"
    monkeypatch.setenv(ph.STAGES_ROOT_ENV, str(stages))
    _drive_hold(stages, "galley", "galley")
    conn = open_queue_db(homes / "seo")
    row = _published_with_comment(conn, "galley", 1, "facebook")
    adapter = MagicMock()
    result = drain_meta_first_comments(conn, adapter_factories={"facebook": lambda: adapter},
                                       now=_LATER)  # fmt: skip
    assert result.held == 1 and adapter.method_calls == [] and not _posted(conn, row)
    _global_hold(homes)
    result = drain_meta_first_comments(conn, adapter_factories={"facebook": lambda: adapter},
                                       now=_LATER)  # fmt: skip
    assert result.hold.startswith("operator hold:") and adapter.method_calls == []


def test_a_stale_comment_correction_waits_for_its_drives_hold(homes, monkeypatch):
    from gomoveshift.publishing.first_comment_stale import run_corrections
    from gomoveshift.publishing.queue import open_queue_db
    from gomoveshift.publishing.youtube_comments import FirstCommentResult

    conn = open_queue_db(homes / "seo")
    rows = [{"id": 1, "project_name": "galley", "platform": "youtube"}]
    monkeypatch.setattr(
        "gomoveshift.publishing.first_comment_stale.pending_first_comment_corrections",
        lambda *a, **k: rows,
    )  # fmt: skip
    client = MagicMock()
    result = FirstCommentResult()
    run_corrections(
        conn, platforms=("youtube",), client_for=lambda _p: client, refused=lambda e: False,
        result=result, held=lambda project: "operator hold: x" if project == "galley" else None,
    )  # fmt: skip
    assert result.held == 1 and client.method_calls == []


def test_a_facebook_caption_edit_is_refused_under_the_hold(homes, tmp_path, monkeypatch):
    from gomoveshift.publishing import facebook_caption_edit as fce
    from gomoveshift.publishing.queue import enqueue, open_queue_db

    sidecar = tmp_path / "plan.json"
    sidecar.write_text(json.dumps({"shorts": [{
        "project_name": "kinsale", "short_index": 3,
        "payloads": {"facebook": {"description": "old words"}},
    }]}))  # fmt: skip
    conn = open_queue_db(homes / "seo")
    enqueue(conn, "kinsale", 3, "facebook", "p1", sidecar_path=str(sidecar))
    conn.execute("UPDATE deliveries SET status='published', platform_upload_id='v-1'")
    conn.commit()
    adapter = MagicMock()
    monkeypatch.setattr(fce, "_adapter", lambda _creds: adapter)
    monkeypatch.setattr(fce, "resolve_caption", lambda short, text, exp: (text, "typed"))
    _global_hold(homes)
    with pytest.raises(fce.CaptionEditRefusedError, match="operator hold"):
        fce.edit_facebook_caption(homes / "seo", None, 1, "new words", apply=True)
    assert adapter.method_calls == []
    assert "old words" in sidecar.read_text()


class _Uploader:
    def __init__(self):
        self.calls = []

    def update_privacy(self, video_id, *, privacy, publish_at=None):
        self.calls.append((video_id, privacy))


def test_library_hygiene_changes_no_live_video_under_the_hold(homes, tmp_path, monkeypatch, capsys):
    from gomoveshift.cli.handlers import library_hygiene as lh

    uploader = _Uploader()
    monkeypatch.setattr(lh, "YouTubeUploader", lambda: uploader)
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(json.dumps({"video_id": "x", "prior_privacy": "public"}) + "\n")
    _global_hold(homes)
    args = SimpleNamespace(apply=True, max=50, ids=None, undo=str(ledger), ledger=None)
    assert lh.cmd_library_hygiene(args, config=None) == 0
    assert uploader.calls == [] and "held" in capsys.readouterr().out
    targets = [SimpleNamespace(id="v1", title="t", privacy="public")]
    with pytest.raises(ph.PublishHeldError):
        lh._set_private(uploader, targets, tmp_path / "l2.jsonl")
    assert uploader.calls == [] and not (tmp_path / "l2.jsonl").exists()


def test_a_youtube_title_sync_writes_nothing_under_the_hold(homes, tmp_path):
    from tools import retitle_apply as ra

    service = MagicMock()
    _global_hold(homes)
    status, extra = ra._push_verified(
        service, "vid1", {"title": "old"}, {"title": "new"}, tmp_path / "audit.jsonl", None
    )
    assert status == ra.HELD and "operator hold" in extra["error"]
    assert service.method_calls == [] and not (tmp_path / "audit.jsonl").exists()
