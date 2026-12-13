"""The shared GPU lock, and its file-level contract with a cooperating process.

The two parties never import each other; they interoperate through the lock
file alone, so the contract is asserted here rather than assumed.
"""

import json
import multiprocessing as mp
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gomoveshift.pipeline.orchestrator_lock import (
    GPU_LOCK_OWNER,
    GpuLockBusyError,
    acquire_gpu_lock,
    gpu_lock_path,
    release_gpu_lock,
)


def test_disabled_when_path_is_empty(monkeypatch):
    monkeypatch.setenv("GMS_GPU_LOCK_PATH", "")
    assert gpu_lock_path() is None
    assert acquire_gpu_lock() == (None, None)


def test_default_path_is_gpu_lock_under_cache_home(monkeypatch, tmp_path):
    monkeypatch.delenv("GMS_GPU_LOCK_PATH", raising=False)
    monkeypatch.setenv("GMS_CACHE_HOME", str(tmp_path))
    assert gpu_lock_path() == tmp_path / "gpu.lock"


def test_env_path_overrides_default(monkeypatch, tmp_path):
    monkeypatch.setenv("GMS_CACHE_HOME", str(tmp_path / "cache"))
    override = tmp_path / "custom.lock"
    monkeypatch.setenv("GMS_GPU_LOCK_PATH", str(override))
    assert gpu_lock_path() == override


def test_acquire_writes_owner_and_pid(tmp_path):
    path = tmp_path / "gpu.lock"
    fd, held = acquire_gpu_lock(wait_s=0, path=path)
    try:
        holder = json.loads(path.read_text())
        assert holder["owner"] == GPU_LOCK_OWNER
        assert holder["pid"] == os.getpid()
        assert held == path
    finally:
        release_gpu_lock(fd, held)


def test_release_does_not_unlink(tmp_path):
    """A deleted-and-recreated lock file is two inodes, hence two holders."""
    path = tmp_path / "gpu.lock"
    fd, held = acquire_gpu_lock(wait_s=0, path=path)
    inode = path.stat().st_ino
    release_gpu_lock(fd, held)
    assert path.exists(), "release must leave the lock file in place"
    assert path.stat().st_ino == inode
    assert json.loads(path.read_text()) == {}


def test_reacquirable_after_release(tmp_path):
    path = tmp_path / "gpu.lock"
    fd, held = acquire_gpu_lock(wait_s=0, path=path)
    release_gpu_lock(fd, held)
    fd2, held2 = acquire_gpu_lock(wait_s=0, path=path)
    release_gpu_lock(fd2, held2)


def _hold(path_str, ready, stop):
    fd, held = acquire_gpu_lock(wait_s=0, path=Path(path_str))
    ready.set()
    stop.wait(30)
    release_gpu_lock(fd, held)


def test_live_holder_blocks_and_the_error_names_it(tmp_path):
    path = tmp_path / "gpu.lock"
    ctx = mp.get_context("spawn")
    ready, stop = ctx.Event(), ctx.Event()
    proc = ctx.Process(target=_hold, args=(str(path), ready, stop))
    proc.start()
    try:
        # A spawn child re-imports this module (and gomoveshift) from scratch; inside a
        # long parallel suite that can take more than 10 s. Only the failure path waits
        # this long.
        assert ready.wait(120), "holder process did not start"
        started = time.monotonic()
        with pytest.raises(GpuLockBusyError) as exc:
            acquire_gpu_lock(wait_s=1.0, path=path)
        assert time.monotonic() - started >= 1.0, "must wait out the holder"
        assert str(proc.pid) in str(exc.value)
    finally:
        stop.set()
        proc.join(10)


def test_a_foreign_holder_is_honoured(tmp_path):
    """A foreign holder writes ``owner``/``pid`` too; flock is the real mutex."""
    path = tmp_path / "gpu.lock"
    import fcntl

    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.write(fd, json.dumps({"owner": "other-process", "pid": os.getpid()}).encode())
    try:
        with pytest.raises(GpuLockBusyError, match="other-process"):
            acquire_gpu_lock(wait_s=0, path=path)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


class _SentinelError(RuntimeError):
    pass


def test_drive_orchestrator_run_takes_the_gpu_lock(tmp_path, monkeypatch):
    """The wiring, not just the helper — an untaken lock is worse than none.

    Patches the acquire call to raise and asserts the exception escapes
    ``run()``, which can only happen if the call site is on the live path.
    """
    from gomoveshift.config import Config
    from gomoveshift.pipeline import drive_orchestrator as mod

    def _boom(*_a, **_k):
        raise _SentinelError("acquire_gpu_lock reached")

    monkeypatch.setattr(mod, "acquire_gpu_lock", _boom)
    source = tmp_path / "src"
    source.mkdir()
    orch = mod.DrivePipelineOrchestrator(config=Config())
    with pytest.raises(_SentinelError):
        orch.run(source_dir=source, output_base=tmp_path / "out")
    # A GPU lock that cannot be taken must roll the run locks back, or every
    # later run on this project dir refuses against a lock nobody holds.
    assert not list(tmp_path.rglob("*.lock")), "run locks leaked on the failure path"


def _held_by(path, owner):
    """Hold ``path`` from a second open file, as another process would."""
    import fcntl

    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.write(fd, json.dumps({"owner": owner, "pid": 4242}).encode())
    return fd


def _drop(fd):
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)


@pytest.fixture
def vram(monkeypatch):
    """Free VRAM (MiB) the share check reads; ``None`` = nvidia-smi failed."""
    from gomoveshift.pipeline import orchestrator_lock as ol

    box = {"free": 6000}
    monkeypatch.setattr(ol, "_vram_free_mib", lambda: box["free"])
    monkeypatch.delenv("GMS_GPU_SHARE_SLOTS", raising=False)
    monkeypatch.delenv("GMS_GPU_SHARE_MIN_FREE_MIB", raising=False)
    return box


def test_a_job_shares_the_gpu_with_a_render_instead_of_waiting(tmp_path, vram):
    path = tmp_path / "gpu.lock"
    render = _held_by(path, GPU_LOCK_OWNER)
    try:
        fd, held = acquire_gpu_lock(wait_s=0, path=path)
        assert held == tmp_path / "gpu.lock.share-0"
        holder = json.loads(held.read_text())
        assert (holder["owner"], holder["pid"], holder["shares"]) == (
            GPU_LOCK_OWNER, os.getpid(), "gpu.lock"
        )  # fmt: skip
        assert json.loads(path.read_text())["pid"] == 4242, "the render's lock is untouched"
        release_gpu_lock(fd, held)
        assert json.loads(held.read_text()) == {}
    finally:
        _drop(render)


@pytest.mark.parametrize("free", [1000, None])
def test_no_share_without_enough_free_vram(tmp_path, vram, free):
    vram["free"] = free
    path = tmp_path / "gpu.lock"
    render = _held_by(path, GPU_LOCK_OWNER)
    try:
        with pytest.raises(GpuLockBusyError):
            acquire_gpu_lock(wait_s=0, path=path)
    finally:
        _drop(render)


def test_never_shares_with_a_foreign_holder(tmp_path, vram):
    path = tmp_path / "gpu.lock"
    other = _held_by(path, "other-process")
    try:
        with pytest.raises(GpuLockBusyError, match="other-process"):
            acquire_gpu_lock(wait_s=0, path=path)
    finally:
        _drop(other)


def test_share_slots_cap_how_many_jobs_join_a_render(tmp_path, vram, monkeypatch):
    path = tmp_path / "gpu.lock"
    render = _held_by(path, GPU_LOCK_OWNER)
    sharer = _held_by(tmp_path / "gpu.lock.share-0", GPU_LOCK_OWNER)
    try:
        with pytest.raises(GpuLockBusyError):
            acquire_gpu_lock(wait_s=0, path=path)
        monkeypatch.setenv("GMS_GPU_SHARE_SLOTS", "2")
        fd, held = acquire_gpu_lock(wait_s=0, path=path)
        assert held == tmp_path / "gpu.lock.share-1"
        release_gpu_lock(fd, held)
    finally:
        _drop(sharer)
        _drop(render)


def test_zero_share_slots_keeps_the_whole_gpu_lock(tmp_path, vram, monkeypatch):
    monkeypatch.setenv("GMS_GPU_SHARE_SLOTS", "0")
    path = tmp_path / "gpu.lock"
    render = _held_by(path, GPU_LOCK_OWNER)
    try:
        with pytest.raises(GpuLockBusyError):
            acquire_gpu_lock(wait_s=0, path=path)
    finally:
        _drop(render)


def test_a_free_gpu_is_taken_whole_not_shared(tmp_path, vram):
    path = tmp_path / "gpu.lock"
    fd, held = acquire_gpu_lock(wait_s=0, path=path)
    assert held == path
    release_gpu_lock(fd, held)


def test_vram_free_reads_nvidia_smi_and_fails_closed(monkeypatch):
    from types import SimpleNamespace

    from gomoveshift.pipeline import orchestrator_lock as ol

    monkeypatch.setattr(ol.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout="4938\n"))  # fmt: skip
    assert ol._vram_free_mib() == 4938

    def boom(*a, **k):
        raise FileNotFoundError("nvidia-smi")

    monkeypatch.setattr(ol.subprocess, "run", boom)
    assert ol._vram_free_mib() is None


def _fake_nvidia_smi(folder, out="4425", rc=0):
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / "nvidia-smi"
    exe.write_text(f"#!/bin/sh\necho {out}\nexit {rc}\n")
    exe.chmod(0o700)
    return exe


def test_vram_free_finds_wsls_nvidia_smi_off_path(tmp_path, monkeypatch):
    """A render started by cron or a service has a PATH without WSL's /usr/lib/wsl/lib:
    the bare-name probe read 'unknown' and no job ever shared the GPU (2026-12-05)."""
    from gomoveshift.pipeline import orchestrator_lock as ol

    _fake_nvidia_smi(tmp_path / "wsl")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(ol, "WSL_NVIDIA_SMI_DIR", tmp_path / "wsl")
    assert ol.nvidia_smi() == str(tmp_path / "wsl" / "nvidia-smi")
    assert ol._vram_free_mib() == 4425


def test_nvidia_smi_on_path_wins_over_wsls_copy(tmp_path, monkeypatch):
    from gomoveshift.pipeline import orchestrator_lock as ol

    _fake_nvidia_smi(tmp_path / "wsl")
    on_path = _fake_nvidia_smi(tmp_path / "bin", out="1000")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setattr(ol, "WSL_NVIDIA_SMI_DIR", tmp_path / "wsl")
    assert ol.nvidia_smi() == str(on_path)
    assert ol._vram_free_mib() == 1000


def test_no_nvidia_smi_anywhere_still_fails_closed(tmp_path, monkeypatch):
    from gomoveshift.pipeline import orchestrator_lock as ol

    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(ol, "WSL_NVIDIA_SMI_DIR", tmp_path / "nowhere")
    assert ol._vram_free_mib() is None


# --- queue order: the render whose video posts soonest takes the card first ---------------

DEAD_PID = 99_999_999  # no such process


def _ticket(path, *, pid, post_at, queued_at=None, label="other", start_ticks=None):
    """A waiter's queue ticket as another process would have left it."""
    qdir = path.with_name(path.name + ".queue")
    qdir.mkdir(exist_ok=True)
    (qdir / f"{pid}.json").write_text(
        json.dumps(
            {
                "pid": pid,
                "start_ticks": start_ticks,
                "post_at": post_at,
                "queued_at": time.time() - 100 if queued_at is None else queued_at,
                "label": label,
            }
        )
    )


def _live_ticket(path, **kw):
    _ticket(path, pid=os.getppid(), **kw)  # the parent process is alive for the whole test


def _queue_files(path):
    qdir = path.with_name(path.name + ".queue")
    return sorted(qdir.glob("*.json")) if qdir.is_dir() else []


def test_an_earlier_post_date_takes_the_card_before_a_waiter_that_waited_longer(tmp_path):
    path = tmp_path / "gpu.lock"
    _live_ticket(path, post_at="2026-12-10T14:00:00-05:00", queued_at=time.time() - 3600)
    with pytest.raises(GpuLockBusyError, match="queued behind"):
        acquire_gpu_lock(wait_s=0, path=path, post_at="2026-12-12T14:00:00-05:00")
    fd, held = acquire_gpu_lock(wait_s=0, path=path, post_at="2026-12-08T14:00:00-05:00")
    release_gpu_lock(fd, held)


def test_a_render_with_no_post_date_ranks_after_any_dated_waiter(tmp_path):
    path = tmp_path / "gpu.lock"
    _live_ticket(path, post_at="2027-06-01T14:00:00-05:00")
    with pytest.raises(GpuLockBusyError):
        acquire_gpu_lock(wait_s=0, path=path)
    path2 = tmp_path / "other.lock"
    _live_ticket(path2, post_at=None)
    fd, held = acquire_gpu_lock(wait_s=0, path=path2, post_at="2027-06-01T14:00:00-05:00")
    release_gpu_lock(fd, held)


def test_equal_post_dates_go_to_whoever_queued_first(tmp_path):
    when = "2026-12-10T14:00:00-05:00"
    path = tmp_path / "gpu.lock"
    _live_ticket(path, post_at=when, queued_at=time.time() - 50)
    with pytest.raises(GpuLockBusyError):
        acquire_gpu_lock(wait_s=0, path=path, post_at=when)
    path2 = tmp_path / "later.lock"
    _live_ticket(path2, post_at=when, queued_at=time.time() + 500)
    fd, held = acquire_gpu_lock(wait_s=0, path=path2, post_at=when)
    release_gpu_lock(fd, held)


def test_a_dead_outranking_ticket_is_ignored(tmp_path):
    path = tmp_path / "gpu.lock"
    _ticket(path, pid=DEAD_PID, post_at="2026-01-01T00:00:00+00:00")
    _live_ticket(path, post_at="2026-01-01T00:00:00+00:00", start_ticks=1)  # pid reused
    fd, held = acquire_gpu_lock(wait_s=0, path=path, post_at="2026-12-12T14:00:00-05:00")
    release_gpu_lock(fd, held)


def test_the_ticket_is_removed_after_acquire_and_after_an_exception(tmp_path, monkeypatch):
    from gomoveshift.pipeline import orchestrator_lock as ol

    path = tmp_path / "gpu.lock"
    other = _held_by(path, "other-process")
    state = {"seen": None}

    def sleep(_s):
        state["seen"] = len(_queue_files(path))
        _drop(other)  # the holder lets go: the next poll takes the lock

    monkeypatch.setattr(ol.time, "sleep", sleep)
    fd, held = acquire_gpu_lock(wait_s=5, path=path, post_at="2026-12-12T14:00:00-05:00")
    release_gpu_lock(fd, held)
    assert state["seen"] == 1, "a waiting render leaves a ticket"
    assert _queue_files(path) == []

    other = _held_by(path, "other-process")

    def boom(_s):
        raise RuntimeError("killed while queued")

    monkeypatch.setattr(ol.time, "sleep", boom)
    try:
        with pytest.raises(RuntimeError):
            acquire_gpu_lock(wait_s=5, path=path, post_at="2026-12-12T14:00:00-05:00")
    finally:
        _drop(other)
    assert _queue_files(path) == []


def test_the_share_slot_also_yields_to_an_outranking_waiter(tmp_path, vram):
    path = tmp_path / "gpu.lock"
    render = _held_by(path, GPU_LOCK_OWNER)
    try:
        _live_ticket(path, post_at="2026-12-10T14:00:00-05:00")
        with pytest.raises(GpuLockBusyError):
            acquire_gpu_lock(wait_s=0, path=path, post_at="2026-12-12T14:00:00-05:00")
        fd, held = acquire_gpu_lock(wait_s=0, path=path, post_at="2026-12-09T14:00:00-05:00")
        assert held == tmp_path / "gpu.lock.share-0"
        release_gpu_lock(fd, held)
    finally:
        _drop(render)


def test_with_nobody_else_waiting_nothing_changes(tmp_path, vram):
    path = tmp_path / "gpu.lock"
    fd, held = acquire_gpu_lock(wait_s=0, path=path, post_at="2026-12-12T14:00:00-05:00")
    assert held == path and _queue_files(path) == []
    release_gpu_lock(fd, held)
    render = _held_by(path, GPU_LOCK_OWNER)
    try:
        fd, held = acquire_gpu_lock(wait_s=0, path=path)
        assert held == tmp_path / "gpu.lock.share-0" and _queue_files(path) == []
        release_gpu_lock(fd, held)
    finally:
        _drop(render)


def test_gpu_queue_status_lists_the_live_waiters_in_rank_order(tmp_path):
    from gomoveshift.pipeline.orchestrator_lock import gpu_queue_status

    path = tmp_path / "gpu.lock"
    _ticket(path, pid=DEAD_PID, post_at="2026-01-01T00:00:00+00:00", label="dead")
    _live_ticket(path, post_at=None, label="undated")
    qdir = path.with_name("gpu.lock.queue")
    (qdir / "7.json").write_text(
        json.dumps({"pid": os.getpid(), "post_at": "2026-12-10T14:00:00-05:00",
                    "queued_at": 1.0, "label": "soon"})
    )  # fmt: skip
    holder = _held_by(path, GPU_LOCK_OWNER)
    try:
        # _held_by records pid 4242, alive on some hosts and not on others; name a live pid.
        os.lseek(holder, 0, os.SEEK_SET)
        os.ftruncate(holder, 0)
        os.write(holder, json.dumps({"owner": GPU_LOCK_OWNER, "pid": os.getpid()}).encode())
        status = gpu_queue_status(path)
    finally:
        _drop(holder)
    assert [w["label"] for w in status["waiting"]] == ["soon", "undated"]
    assert status["holder"]["owner"] == GPU_LOCK_OWNER
    assert status["shares"] == []


def test_a_day_reel_goes_ahead_of_a_waiting_render_that_posts_later(tmp_path, vram, monkeypatch):
    """A day reel posts today, so it never yields to a backlog render waiting for a later slot."""
    from gomoveshift.publishing import day_reels

    path = tmp_path / "gpu.lock"
    monkeypatch.setenv("GMS_GPU_LOCK_PATH", str(path))
    render = _held_by(path, GPU_LOCK_OWNER)
    try:
        # The day reel ranks as posting now, so the waiting render must post
        # after now -- a fixed date here goes stale the day it passes.
        later = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
        _live_ticket(path, post_at=later, queued_at=time.time() - 3600)
        with day_reels.shared_gpu_lock():
            assert (tmp_path / "gpu.lock.share-0").is_file()
    finally:
        _drop(render)
