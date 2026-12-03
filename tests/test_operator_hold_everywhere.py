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
"""

from __future__ import annotations

import ast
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
}

_META_SEGMENTS = {"/video_reels", "/media_publish", "/photos", "/feed"}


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
