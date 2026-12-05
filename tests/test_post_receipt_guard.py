"""Guard: no posting route can finish without a proof receipt being written.

The receipt step is route-agnostic: it sweeps every ``deliveries`` row that is
``published``, whoever moved it there. These tests pin the three things that keep
that true: the drain pass runs the step after draining, every module that can move
a row to ``published`` is a known route, and a row published by each route gets its
receipt. A new route fails here until someone checks it is covered."""

from __future__ import annotations

import ast
import json
from datetime import timedelta
from pathlib import Path
from unittest import mock

import pytest

import gomoveshift
from gomoveshift.cli.handlers import queue_receipt
from gomoveshift.cli.handlers.dispatch_queue import cmd_dispatch_queue
from gomoveshift.publishing import post_receipt as pr
from gomoveshift.publishing import post_receipt_store as store
from gomoveshift.publishing import queue as q
from gomoveshift.publishing.dispatch import DrainResult

from test_cli_dispatch_queue import _args, _config
from post_receipt_fakes import (
    COMMENTS,
    NOW,
    POST_IDS,
    SLOT,
    all_stories,
    fake_visual,
    readers,
    seed_item,
)

PACKAGE = Path(gomoveshift.__file__).parent

#: Every function that can move a delivery row to ``published``, and why its rows get
#: a receipt. All of them write the queue's ``deliveries`` table, which
#: ``run_post_receipts`` sweeps after every drain pass; the photo deliveries also run
#: in the media bridge, whose spool is swept too (``GMS_PHOTO_POST_QUEUE_DB``).
KNOWN_ROUTES = {
    "console/pubqueue.py": {"mark_published": "a row confirmed live by hand: swept"},
    "publishing/day_reel_gate.py": {"close_already_live": "already-live day reel: swept"},
    "publishing/dispatch.py": {
        "drain_queue": "every adapter's publish within the drain: swept after it",
        "reconcile_awaiting_ig": "Instagram retry route: swept",
        "reconcile_awaiting_manual": "manual-publish reconcile: swept",
    },
    "publishing/facebook_adapter.py": {
        "_reconcile": "Facebook retry route: swept",
        "publish": "Facebook reel/video: swept",
    },
    "publishing/facebook_photo_set_delivery.py": {
        "_confirm": "photo post, set: swept (queue or bridge spool)"
    },
    "publishing/handlers.py": {
        "attempt": "TikTok handler (TikTok is outside the receipt)",
        "make_tiktok_handler": "TikTok handler (TikTok is outside the receipt)",
    },
    "publishing/instagram_adapter.py": {"_publish": "Instagram reel: swept"},
    "publishing/instagram_photo_delivery.py": {
        "_confirm": "photo post, Instagram: swept (queue or bridge spool)"
    },
    "publishing/photo_adapter.py": {"publish": "photo adapter: swept"},
    "publishing/queue.py": {"confirm_facebook_photo": "photo post, Facebook: swept"},
    "publishing/tiktok_pack.py": {"reconcile_packed": "TikTok pack (outside the receipt)"},
    "publishing/youtube_adapter.py": {"publish": "YouTube Short: swept"},
}


def _publishes(node) -> bool:
    import re

    sql = re.compile(r"SET\s+status\s*=\s*'published'", re.I)
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            name = getattr(n.func, "id", getattr(n.func, "attr", None))
            if name == "transition":
                targets = list(n.args[3:4]) + [k.value for k in n.keywords if k.arg == "new_status"]
                for a in targets:
                    if isinstance(a, ast.Constant) and a.value == "published":
                        return True
                    if getattr(a, "id", getattr(a, "attr", None)) == "STATUS_PUBLISHED":
                        return True
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and sql.search(n.value):
            return True
    return False


def _functions(tree):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def test_every_route_that_publishes_a_row_is_known_to_the_receipt():
    found = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {fn.name for fn in _functions(tree) if _publishes(fn)}
        if names:
            found[path.relative_to(PACKAGE).as_posix()] = names
    known = {module: set(fns) for module, fns in KNOWN_ROUTES.items()}
    new = {m: sorted(f - known.get(m, set())) for m, f in found.items() if f - known.get(m, set())}
    gone = {m: sorted(f - found.get(m, set())) for m, f in known.items() if f - found.get(m, set())}
    assert not new, (
        f"new route(s) that publish a delivery: {new}. Make sure the item gets its proof "
        "receipt (run_post_receipts sweeps the queue's deliveries; anything posting "
        "elsewhere needs its own sweep), then add it to KNOWN_ROUTES with the reason."
    )
    assert not gone, f"stale KNOWN_ROUTES entries: {gone}"


def test_every_drain_pass_writes_receipts_after_it_drains():
    callers = []
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in _functions(tree):
            drains = [
                n.lineno
                for n in ast.walk(fn)
                if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "drain_queue"
            ]
            if not drains:
                continue
            receipts = [
                n.lineno
                for n in ast.walk(fn)
                if isinstance(n, ast.Call)
                and getattr(n.func, "id", None) in ("_run_post_receipts", "run_post_receipts")
            ]
            callers.append(fn.name)
            assert receipts and max(receipts) > max(drains), (
                f"{path.relative_to(PACKAGE)}:{fn.name} drains the queue without writing "
                "the proof receipts after it"
            )
    # The CLI's pass: cmd_dispatch_queue writes the drain's heartbeat around
    # _dispatch_queue (#818), which drains and then writes the receipts.
    assert "_dispatch_queue" in callers
    wrapper = next(
        fn
        for fn in _functions(ast.parse((PACKAGE / "cli/handlers/dispatch_queue.py").read_text()))
        if fn.name == "cmd_dispatch_queue"
    )
    assert any(
        isinstance(n, ast.Call) and getattr(n.func, "id", None) == "_dispatch_queue"
        for n in ast.walk(wrapper)
    ), "cmd_dispatch_queue no longer runs the pass that writes the receipts"


# --- a row published by each route gets its receipt -----------------------------------------


def _run(conn, tmp_path, **kw):
    return store.run_due_receipts(
        conn, storage_path=tmp_path / "seo", readers=readers(), now=NOW,
        story_needed_for=kw.pop("story_needed_for", all_stories), visual=fake_visual,
        sleep=lambda s: None, **kw,
    )  # fmt: skip


@pytest.fixture
def conn(tmp_path):
    c = q.open_queue_db(tmp_path / "seo")
    try:
        yield c
    finally:
        c.close()


@pytest.mark.parametrize(
    "source",
    [
        q.PUBLISHED_AT_PLATFORM_CONFIRMED,
        q.PUBLISHED_AT_PLATFORM_RECONCILED,
        q.PUBLISHED_AT_OPERATOR_CONFIRMED,
        q.PUBLISHED_AT_PLATFORM_SCHEDULED,
        q.PUBLISHED_AT_PLATFORM_LIVE,
        None,
    ],
)
def test_a_row_published_by_any_route_gets_its_receipt(conn, tmp_path, source):
    ids = seed_item(conn, tmp_path)
    conn.execute(
        "UPDATE deliveries SET published_at_source=? WHERE id IN (?,?,?)", (source, *ids.values())
    )
    conn.commit()
    assert _run(conn, tmp_path).written == 1
    assert store.stored(conn, "day-reel-abc123#0")[0]["verdict"] == "green"


def test_a_row_confirmed_live_by_hand_gets_its_receipt(conn, tmp_path):
    """``console/pubqueue.mark_published`` -- the real function, on a parked row."""
    from gomoveshift.console.pubqueue import mark_published

    ids = seed_item(conn, tmp_path, platforms=("instagram", "youtube"))
    sidecar = conn.execute("SELECT sidecar_path FROM deliveries LIMIT 1").fetchone()[0]
    did = q.enqueue(
        conn, "day-reel-abc123", 0, "facebook", "HASH1", sidecar_path=sidecar,
        scheduled_at=SLOT.isoformat(), first_comment_text=COMMENTS["facebook"],
    )  # fmt: skip
    q.transition(conn, did, "queued", "needs_operator")
    conn.commit()
    mark_published(
        tmp_path / "seo" / "social_queue.sqlite3", did, platform_post_id=POST_IDS["facebook"]
    )
    conn.execute(
        "UPDATE deliveries SET published_at=?, first_comment_posted_at=? WHERE id=?",
        ((SLOT + timedelta(minutes=1)).isoformat(), NOW.isoformat(), did),
    )
    conn.commit()
    assert ids
    assert _run(conn, tmp_path).written == 1
    receipt = store.stored(conn, "day-reel-abc123#0")[0]
    assert receipt["platforms"]["facebook"]["post_id"] == POST_IDS["facebook"]


@pytest.mark.parametrize("upload_kind", sorted(pr.PHOTO_UPLOAD_KINDS))
def test_a_photo_delivery_published_by_raw_sql_gets_its_receipt(conn, tmp_path, upload_kind):
    """The photo deliveries publish with their own SQL, not ``transition``."""
    ids = seed_item(conn, tmp_path, platforms=("facebook",))
    conn.execute("UPDATE deliveries SET upload_kind=? WHERE id=?", (upload_kind, ids["facebook"]))
    conn.commit()
    assert _run(conn, tmp_path).written == 1
    assert store.stored(conn, "day-reel-abc123#0")[0]["platforms"]["facebook"]


# --- end to end: the hourly drain pass ---------------------------------------------------------


@pytest.fixture
def drain_env(monkeypatch, tmp_path):
    monkeypatch.setenv("GMS_TIKTOK_MODE", "inbox")
    monkeypatch.setenv("GMS_TIKTOK_PACK_DIR", str(tmp_path / "pack"))
    monkeypatch.setenv("GMS_CONSOLE_DATA_DIR", str(tmp_path / "_console"))
    monkeypatch.delenv(queue_receipt.PHOTO_POST_QUEUE_ENV, raising=False)
    monkeypatch.setattr(queue_receipt, "_LazyReaders", lambda config: readers())
    monkeypatch.setattr("gomoveshift.publishing.post_receipt_readers.draw_visual", fake_visual)
    monkeypatch.setattr(queue_receipt, "story_needs", lambda project, kind, surfaces=None: {})


def _drain_publishes(tmp_path):
    def drain(conn, handlers, **_kw):
        seed_item(conn, tmp_path, project="proj")
        return DrainResult(attempted=3, succeeded=3)

    return drain


def _dispatch(tmp_path, capsys, drain):
    with (
        mock.patch("gomoveshift.cli.handlers.dispatch_queue._build_routed_handlers"),
        mock.patch("gomoveshift.cli.handlers.dispatch_queue.drain_queue", side_effect=drain),
    ):
        rc = cmd_dispatch_queue(_args(apply=True), _config(tmp_path, tiktok="first_party"))
    assert rc == 0
    return [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()]


def test_the_hourly_drain_writes_the_receipt_of_what_it_posted(tmp_path, capsys, drain_env):
    q.open_queue_db(tmp_path).close()
    lines = _dispatch(tmp_path, capsys, _drain_publishes(tmp_path))
    assert lines[-1].startswith("attempted=3 succeeded=3")
    assert "receipts_written=1" in lines[-1]
    assert "  PROOF RECEIPT proj#0 (short) GREEN" in lines[:-1]
    conn = q.open_queue_db(tmp_path)
    try:
        (receipt,) = store.stored(conn, "proj#0")
    finally:
        conn.close()
    assert receipt["verdict"] == "green"
    assert Path(json.loads(json.dumps(receipt))["platforms"]["facebook"]["link"])


def test_a_red_receipt_is_counted_on_the_drain_summary(tmp_path, capsys, drain_env, monkeypatch):
    monkeypatch.setattr(
        queue_receipt, "_LazyReaders", lambda config: readers(facebook={"link": None})
    )
    q.open_queue_db(tmp_path).close()
    lines = _dispatch(tmp_path, capsys, _drain_publishes(tmp_path))
    assert "receipts_written=1 receipts_red=1" in lines[-1]
    assert "  PROOF RECEIPT proj#0 (short) RED" in lines[:-1]


def test_a_receipt_step_that_breaks_never_fails_the_drain(tmp_path, capsys, drain_env, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(queue_receipt, "run_post_receipts", broken)
    q.open_queue_db(tmp_path).close()
    lines = _dispatch(tmp_path, capsys, _drain_publishes(tmp_path))
    assert lines[-1].startswith("attempted=3 succeeded=3")
    assert "receipt_errors=1" in lines[-1]
    assert "  error: receipts: not run (RuntimeError: disk full)" in lines[:-1]


def test_the_photo_post_spool_is_swept_too(tmp_path, capsys, drain_env, monkeypatch):
    """The photo post runs in the media bridge with its own queue file: its items
    are read from there (read-only) and their receipts written here."""
    spool_dir = tmp_path / "bridge"
    spool = q.open_queue_db(spool_dir)
    try:
        ids = seed_item(spool, tmp_path, project="photo-post-day-4", platforms=("facebook",))
        spool.execute(
            "UPDATE deliveries SET upload_kind=?, sidecar_path=NULL WHERE id=?",
            (q.FACEBOOK_PHOTO_KIND, ids["facebook"]),
        )
        spool.execute(
            "INSERT INTO facebook_photo_attempts (delivery_id, plan_sha256, item_index, "
            "request_json, write_started_at) VALUES (?,?,?,?,?)",
            (
                ids["facebook"],
                "p" * 64,
                0,
                json.dumps({"caption": "Day 4 approved"}),
                NOW.isoformat(),
            ),
        )
        spool.commit()
    finally:
        spool.close()
    before = (spool_dir / "social_queue.sqlite3").read_bytes()
    monkeypatch.setenv(queue_receipt.PHOTO_POST_QUEUE_ENV, str(spool_dir / "social_queue.sqlite3"))
    monkeypatch.setattr(
        queue_receipt,
        "_LazyReaders",
        lambda config: readers(facebook={"caption": "Day 4 approved"}),
    )
    q.open_queue_db(tmp_path).close()
    lines = _dispatch(tmp_path, capsys, lambda conn, handlers, **kw: DrainResult())
    assert "receipts_written=1" in lines[-1]
    conn = q.open_queue_db(tmp_path)
    try:
        (receipt,) = store.stored(conn, "photo-post-day-4#0")
    finally:
        conn.close()
    assert receipt["source"] == pr.SOURCE_PHOTO_SPOOL
    assert receipt["kind"] == pr.KIND_PHOTO_POST
    assert receipt["platforms"]["facebook"]["caption"]["match"] is True
    assert "signed request" in receipt["platforms"]["facebook"]["caption"]["approved_source"]
    assert (spool_dir / "social_queue.sqlite3").read_bytes() == before
