"""One gate for heavy side jobs: a render always wins (note 200).

A heavy side job is work that can wait for a render to finish: bulk photo develops,
astro stacks, model downloads and exports, video scans, proof renders, and any job
the owner runs by hand on the render box (a voice test, say). On 2026-12-06 a render
failed with ffmpeg "Cannot allocate memory" while such a job held about 11 GB; that
job had checked free memory once, at its start. So the check now never stops:

* **Before it starts** a side job takes the gate (``heavy-job.lock``, beside the shared
  GPU lock). It is refused while any render runs, while free memory is under the
  headroom, or while another side job holds the gate (one heavy side job at a time).
* **While it runs** its supervisor checks every ``GMS_HEAVY_JOB_POLL_S`` seconds
  (default 2). When a render starts or free memory (``MemAvailable``) falls under
  ``GMS_HEAVY_JOB_MIN_FREE_MIB`` (default 4096), the job's process group gets SIGTERM,
  then SIGKILL after ``GMS_HEAVY_JOB_GRACE_S`` (default 10), and the reason is written
  to ``heavy-job.lock.last-stop.json`` (and to ``GMS_HEAVY_JOB_STOP_RECORD`` when set).
* **A render never waits on it.** Every render claims first (:func:`claim_for_render`:
  ``acquire_gpu_lock`` does it for drives, day reels and host-worker jobs, ``cli.main``
  for the renders that take no GPU lock). The claim stops a running side job itself:
  SIGTERM to its supervisor, then SIGKILL to its group once the grace is up, and the
  render goes on. It never raises and never waits longer than the grace.

What counts as a render: a live claim (``heavy-job.lock.renders/<pid>.json``, pid and
start time checked), or this pipeline's holder of the GPU lock or a share slot whose pid
is alive and started before it took the lock. Local inference holding the GPU lock is
not a render. A claim, gate or lock left by a dead process (or by a pid since reused) is
ignored, so nothing stale blocks a side job for ever.

Entry points: ``python -m gomoveshift.heavy_jobs run --label NAME -- CMD...`` runs any
command as a side job; :func:`ensure_supervised` makes a script re-run itself under the
gate; ``cli.main`` runs every command in :data:`SIDE_JOB_COMMANDS` this way. Every CLI
command is classified below, and ``tests/test_heavy_jobs_gate.py`` fails a command, a
heavy-library module or a launcher that is not.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional, Sequence

from gomoveshift._process_group import kill_group, popen_kwargs, signal_group_of, terminate_group
from gomoveshift.pipeline._file_lock import lock_exclusive, unlock

logger = logging.getLogger(__name__)

GATE_PATH_ENV = "GMS_HEAVY_JOB_LOCK_PATH"
MIN_FREE_ENV = "GMS_HEAVY_JOB_MIN_FREE_MIB"
POLL_ENV = "GMS_HEAVY_JOB_POLL_S"
GRACE_ENV = "GMS_HEAVY_JOB_GRACE_S"
#: set in a supervised side job's environment to the gate holder's job id
JOB_ID_ENV = "GMS_HEAVY_JOB_ID"
#: optional file a supervisor writes its refusal or stop reason to (the host worker's)
STOP_RECORD_ENV = "GMS_HEAVY_JOB_STOP_RECORD"

GATE_NAME = "heavy-job.lock"
GATE_OWNER = "heavy-job"
#: free memory (MiB, ``MemAvailable``) a side job must leave; under it the job stops
DEFAULT_MIN_FREE_MIB = 4096
DEFAULT_POLL_S = 2.0
DEFAULT_GRACE_S = 10.0
#: a refused or stopped side job exits with EX_TEMPFAIL: try again after the render
EXIT_STOPPED = 75

# ─── What every CLI command is ────────────────────────────────────────────
# A command is named by its top-level word, or ``(word, subcommand)`` where only some
# subcommands are heavy. ``tests/test_heavy_jobs_gate.py`` fails any parser command
# that is in none of these sets, or in more than one.

#: renders that claim through ``acquire_gpu_lock`` themselves (a drive's Phase D upload
#: drops the lock and the claim with it)
GPU_LOCK_RENDERS = frozenset({"drive", "day-reels"})
#: renders that take no GPU lock: ``cli.main`` claims for them, for the process's life
RENDER_COMMANDS = frozenset(
    {
        "pipeline",
        "process",
        "batch",
        "journal-day",
        "route-story-film",
        ("photos", "reel"),
        ("photos", "daylight-timelapse"),
    }
)
#: heavy side jobs: run under the gate, stopped the moment a render starts
SIDE_JOB_COMMANDS = frozenset(
    {
        "analyze",
        "find-stops",
        "narrate",  # VoxCPM on torch, CPU only: the 2026-12-06 side job that held 11 GB
        "reel-audio",
        "route-story-prepare",
        "route-story-proof",
        ("review-set", "render"),
        ("photos", "sort"),
        ("photos", "ingest"),
        ("photos", "develop"),
        ("photos", "fetch-models"),
        ("photos", "astro"),
        ("photos", "astro-combine"),
        ("photos", "astro-inspect"),
        ("photos", "night"),
    }
)
#: everything else: reads, posting, queue and catalog work, reports
LIGHT_COMMANDS = frozenset(
    {
        "server",
        "console",
        "scan",
        "upload",
        "cleanup",
        "ingest",  # chapter joins and the episode plan; it re-execs under tmux
        "enqueue-plan",
        "enqueue-asset",
        "journal-captions",
        "used-media",
        "spend",
        "journal-secret",
        "dispatch-queue",
        "queue",
        "catalog-inventory",
        "catalog-classify",
        "catalog-fetch",
        "catalog-retire-title",
        "publishing-status",
        "publish-journal",
        "schedule",
        "status",
        "health",
        "sync-site",
        "privacy-road",
        "route-story-verify",
        "clip-claims",
        "reconcile-playlists",
        "comments",
        "metrics",
        "platform-decline",
        "post-anomaly",
        "doctor",
        "youtube-auth",
        "library-hygiene",
        "rehearse",
        "drill",
        "llm-check",  # asks a model provider whether it is free to call
        ("review-set", "scan"),
        ("review-set", "stops"),
        ("review-set", "pairs"),
        ("photos", "generate"),
        ("photos", "publish"),
        ("photos", "release"),
        ("photos", "status"),
        ("photos", "cleanup"),
        ("photos", "batch"),
        ("photos", None),  # bare ``photos``: prints help
    }
)
#: ``python -m`` entry points inside the package, besides the CLI. ``render`` ones claim
#: (:func:`claim_for_render`) and ``side`` ones re-run under the gate
#: (:func:`ensure_supervised`) in their ``__main__`` block; ``render-child`` ones are only
#: started by a render that has already claimed. The gate test fails an unlisted one.
MODULE_ENTRY_POINTS = {
    "gomoveshift/__main__.py": "light",  # the CLI: classified per command above
    "gomoveshift/cli/__init__.py": "light",
    "gomoveshift/heavy_jobs.py": "light",  # the gate itself
    "gomoveshift/hostworker/__main__.py": "light",  # the worker loop; its jobs are commands
    "gomoveshift/hostworker/launch.py": "light",
    "gomoveshift/analysis/shorts_extractor.py": "render",
    "gomoveshift/pipeline/route_story/film.py": "render",
    "gomoveshift/publishing/day_reel_cpu.py": "render-child",  # day_reels.render_on_cpu
    "gomoveshift/pipeline/route_story/continuity.py": "side",
    "gomoveshift/pipeline/graph_doc.py": "light",
    "gomoveshift/pipeline/metricool_csv_audit.py": "light",
    "gomoveshift/pipeline/redrive_ost.py": "light",  # OST text only, no encode
    "gomoveshift/pipeline/thumbnail_text_overlay.py": "light",
    "gomoveshift/publishing/day_reel_text_check.py": "light",
    "gomoveshift/publishing/reel_quote.py": "light",  # picks a quote record, no encode
    "gomoveshift/publishing/token_expiry.py": "light",
    "gomoveshift/tracking/volume.py": "light",
}
#: modules that import a heavy library (models, RAW decoding, inference), and which kind of
#: command reaches them. The gate test fails a module that imports one and is not listed,
#: so a new heavy path is classified before it ships.
HEAVY_LIBRARY_MODULES = {
    "gomoveshift/analysis/ocr.py": "render and side",  # drive analysis; analyze, find-stops
    "gomoveshift/cli/handlers/photos.py": "side",
    "gomoveshift/narration.py": "side",  # narrate: VoxCPM on torch  # photos astro / night / develop handlers
    "gomoveshift/pipeline/blur_gate.py": "render",  # drive privacy blur (onnxruntime)
    "gomoveshift/pipeline/photos/aesthetic.py": "side and light",  # photos sort; generate
    "gomoveshift/pipeline/photos/astro_calibrate.py": "side",  # photos astro
    "gomoveshift/pipeline/photos/develop.py": "render and side",  # reels; develop, sort
    "gomoveshift/pipeline/photos/night_products.py": "side",  # photos night
    "gomoveshift/pipeline/photos/sort_groups.py": "side",  # photos sort
    "gomoveshift/pipeline/quality.py": "render",  # ML upscale of stills in a render
    "gomoveshift/pipeline/route_story/hud.py": "render",  # route-story film photo cards
}
#: libraries whose import marks a module heavy (see :data:`HEAVY_LIBRARY_MODULES`)
HEAVY_LIBRARIES = frozenset(
    {
        "torch",
        "onnxruntime",
        "whisper",
        "faster_whisper",
        "transformers",
        "huggingface_hub",
        "open_clip",
        "TTS",
        "realesrgan",
        "easyocr",
        "paddleocr",
        "rawpy",
    }
)
#: where a parsed command's subcommand lives
_SUBCOMMAND_DEST = {"photos": "photos_command", "review-set": "review_set_action"}


def command_key(args: Any) -> Any:
    """``word`` or ``(word, subcommand)`` for parsed CLI ``args``."""
    command = getattr(args, "command", None)
    dest = _SUBCOMMAND_DEST.get(command)
    return (command, getattr(args, dest, None)) if dest else command


def command_kind(args: Any) -> str:
    """``render``, ``gpu-render``, ``side`` or ``light`` for parsed CLI ``args``."""
    key = command_key(args)
    word = key[0] if isinstance(key, tuple) else key
    for kind, names in (
        ("gpu-render", GPU_LOCK_RENDERS),
        ("render", RENDER_COMMANDS),
        ("side", SIDE_JOB_COMMANDS),
    ):
        if key in names or word in names:
            return kind
    return "light"


def argv_kind(argv: Sequence[str]) -> str:
    """:func:`command_kind` for an unparsed command line (``["photos", "sort", ...]``)."""
    word = argv[0] if argv else None
    sub = None
    if word in _SUBCOMMAND_DEST:
        sub = next((a for a in argv[1:] if not a.startswith("-")), None)
    return command_kind(argparse.Namespace(command=word, **{_SUBCOMMAND_DEST.get(word, "_"): sub}))


def command_label(args: Any) -> str:
    key = command_key(args)
    return " ".join(str(k) for k in key if k) if isinstance(key, tuple) else str(key)


# ─── Settings ─────────────────────────────────────────────────────────────


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
    except ValueError:
        return default
    return value if value >= 0 else default


def min_free_mib() -> int:
    return int(_env_float(MIN_FREE_ENV, DEFAULT_MIN_FREE_MIB))


def poll_s() -> float:
    return max(0.05, _env_float(POLL_ENV, DEFAULT_POLL_S))


def grace_s() -> float:
    return _env_float(GRACE_ENV, DEFAULT_GRACE_S)


def gate_path() -> Path:
    """``GMS_HEAVY_JOB_LOCK_PATH``, else ``heavy-job.lock`` beside the shared GPU lock
    (every cooperating process is already pointed at that), else under the cache home."""
    raw = os.environ.get(GATE_PATH_ENV, "").strip()
    if raw:
        return Path(raw)
    from gomoveshift.pipeline.orchestrator_lock import gpu_lock_path

    gpu = gpu_lock_path()
    if gpu is not None:
        return gpu.with_name(GATE_NAME)
    from gomoveshift.paths import gms_cache_home

    return gms_cache_home() / GATE_NAME


def gate_beside(lock_path: Path) -> Path:
    """The gate for a render holding ``lock_path``: ``GMS_HEAVY_JOB_LOCK_PATH``, else beside it."""
    raw = os.environ.get(GATE_PATH_ENV, "").strip()
    return Path(raw) if raw else lock_path.with_name(GATE_NAME)


def _claims_dir(gate: Path) -> Path:
    return gate.with_name(f"{gate.name}.renders")


def _stop_file(gate: Path) -> Path:
    return gate.with_name(f"{gate.name}.last-stop.json")


def _preempt_file(gate: Path) -> Path:
    return gate.with_name(f"{gate.name}.preempt.json")


# ─── Processes ────────────────────────────────────────────────────────────


def _proc_stat(pid: int) -> Optional[list[str]]:
    """Fields of ``/proc/<pid>/stat`` after the command name, or None when gone."""
    if not isinstance(pid, int) or pid <= 0:
        return None
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    return text[text.rfind(")") + 2 :].split()


def start_ticks(pid: int) -> Optional[int]:
    fields = _proc_stat(pid)
    try:
        return int(fields[19]) if fields else None
    except (IndexError, ValueError):
        return None


def _alive(pid: Any, ticks: Any = None) -> bool:
    """``pid`` runs (not a zombie) and, when ``ticks`` is given, is the same process."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    fields = _proc_stat(pid)
    if fields is None:
        if Path("/proc/self/stat").exists():
            return False  # Linux: no /proc entry, no process
        # no /proc (macOS, Windows): ask psutil; never os.kill(pid, 0), which on Windows is
        # CTRL_C_EVENT, not a probe
        import psutil

        try:
            return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return False
        except psutil.Error:
            return True
    if fields and fields[0] in ("Z", "X"):
        return False
    if ticks is not None:
        try:
            return int(fields[19]) == int(ticks)
        except (IndexError, ValueError, TypeError):
            return True
    return True


def _session(pid: Any) -> Optional[int]:
    fields = _proc_stat(pid) if isinstance(pid, int) else None
    try:
        return int(fields[3]) if fields else None
    except (IndexError, ValueError):
        return None


def _boot_epoch() -> Optional[float]:
    try:
        for line in Path("/proc/stat").read_text().splitlines():
            if line.startswith("btime "):
                return float(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def _started_after(pid: int, iso: Any) -> bool:
    """True when ``pid`` started after ``iso``: the pid was reused since that holder wrote it."""
    ticks, boot = start_ticks(pid), _boot_epoch()
    try:
        when = datetime.fromisoformat(str(iso)).timestamp()
        hz = os.sysconf("SC_CLK_TCK")
    except (ValueError, OSError, AttributeError):
        return False
    if ticks is None or boot is None:
        return False
    return boot + ticks / hz > when + 2.0


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload))
    os.replace(tmp, path)


def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


# ─── Is a render running? ─────────────────────────────────────────────────


def _live_claims(gate: Path) -> list[dict]:
    live = []
    try:
        files = sorted(_claims_dir(gate).glob("*.json"))
    except OSError:
        return []
    for f in files:
        claim = _read_json(f)
        if _alive(claim.get("pid"), claim.get("start_ticks")):
            live.append(claim)
        else:
            f.unlink(missing_ok=True)  # a dead render's claim: never blocks anything
    return live


def _lock_holder_is_render(path: Path) -> Optional[dict]:
    from gomoveshift.pipeline.orchestrator_lock import GPU_LOCK_OWNER, _read_lock_metadata

    meta = _read_lock_metadata(path) if path.is_file() else {}
    pid = meta.get("pid")
    if meta.get("owner") != GPU_LOCK_OWNER or not _alive(pid):
        return None
    if _started_after(pid, meta.get("acquired")):
        return None  # the holder died and its pid now names another process
    return {"pid": pid, "label": f"GPU lock holder ({path.name})", "acquired": meta.get("acquired")}


def render_holders(gate: Optional[Path] = None, *, exclude_session: Optional[int] = None
                   ) -> list[dict]:  # fmt: skip
    """Every live render: claims, then this pipeline's GPU-lock and share-slot holders.
    ``exclude_session``: leave out processes of that session (a side job's own children)."""
    gate = gate if gate is not None else gate_path()
    holders = _live_claims(gate)
    from gomoveshift.pipeline.orchestrator_lock import gpu_lock_path

    gpu = gpu_lock_path()
    if gpu is not None:
        seen = {h.get("pid") for h in holders}
        for path in [gpu, *sorted(gpu.parent.glob(f"{gpu.name}.share-*"))]:
            holder = _lock_holder_is_render(path)
            if holder and holder["pid"] not in seen:
                holders.append(holder)
                seen.add(holder["pid"])
    if exclude_session is not None:
        holders = [h for h in holders if _session(h.get("pid")) != exclude_session]
    return holders


def free_memory_mib() -> Optional[int]:
    """``MemAvailable`` in MiB (psutil's ``available`` off Linux), or None where neither can be
    read (then memory never stops a job)."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    try:
        import psutil

        return int(psutil.virtual_memory().available) // (1024 * 1024)
    except Exception:  # noqa: BLE001 -- unknown memory never stops a job
        return None


def _holder_text(holder: dict) -> str:
    return f"{holder.get('label') or 'a render'} (pid {holder.get('pid')})"


#: why a side job is refused or stopped; all but ``signal`` mean "try again later"
CAUSE_RENDER, CAUSE_MEMORY, CAUSE_BUSY, CAUSE_SIGNAL = "render", "memory", "busy", "signal"
RETRY_CAUSES = frozenset({CAUSE_RENDER, CAUSE_MEMORY, CAUSE_BUSY})


def why_not(gate: Optional[Path] = None, *, exclude_session: Optional[int] = None,
            include_gate: bool = False) -> Optional[tuple[str, str]]:  # fmt: skip
    """``(cause, reason)`` a heavy side job may not run now, or None. ``include_gate``:
    another side job holding the gate counts too (before a job takes it)."""
    holders = render_holders(gate, exclude_session=exclude_session)
    if holders:
        return CAUSE_RENDER, f"a render is running: {_holder_text(holders[0])}"
    free, need = free_memory_mib(), min_free_mib()
    if free is not None and free < need:
        return CAUSE_MEMORY, f"only {free} MiB memory free, {need} MiB must stay free"
    if include_gate:
        other = gate_holder(gate)
        if other is not None:
            return CAUSE_BUSY, (f"another heavy side job is running: {other.get('label') or '?'}"
                                f" (pid {other.get('pid', '?')})")  # fmt: skip
    return None


def refusal(gate: Optional[Path] = None, *, exclude_session: Optional[int] = None,
            include_gate: bool = False) -> Optional[str]:  # fmt: skip
    """The reason text of :func:`why_not`, or None."""
    found = why_not(gate, exclude_session=exclude_session, include_gate=include_gate)
    return found[1] if found else None


def wait_until_clear(wait_s: float, *, gate: Optional[Path] = None,
                     sleep: Callable[[float], None] = time.sleep) -> Optional[str]:  # fmt: skip
    """Wait up to ``wait_s`` until a side job could start (no render, enough memory, the gate
    free): None once clear, else the reason."""
    deadline = time.monotonic() + max(0.0, wait_s)
    while True:
        why = refusal(gate, include_gate=True)
        if why is None or time.monotonic() >= deadline:
            return why
        sleep(min(poll_s(), max(0.0, deadline - time.monotonic())) or 0.05)


# ─── The gate a side job holds ────────────────────────────────────────────


class HeavyJobRefusedError(RuntimeError):
    """A heavy side job may not start now (a render, low memory, or another side job)."""

    def __init__(self, reason: str, cause: str = CAUSE_RENDER) -> None:
        super().__init__(reason)
        self.cause = cause


class GateHandle(NamedTuple):
    fd: int
    path: Path
    job_id: str


def _gate_busy(gate: Path) -> bool:
    """Whether a side job holds the gate. Takes the flock for an instant when free: only side
    jobs take the gate, and one that starts in that instant is refused, which a render wants."""
    try:
        fd = os.open(gate, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError:
        return False
    try:
        lock_exclusive(fd, blocking=False)
    except BlockingIOError:
        return True
    except OSError:
        return False
    else:
        unlock(fd)
        return False
    finally:
        os.close(fd)


def gate_holder(gate: Optional[Path] = None) -> Optional[dict]:
    """The live side job holding the gate, or None."""
    gate = gate if gate is not None else gate_path()
    if not gate.is_file():
        return None
    meta = _read_json(gate)
    supervisor = _alive(meta.get("pid"), meta.get("start_ticks"))
    # the child inherits the gate's descriptor, so a child whose supervisor was killed still
    # holds the gate and still counts: a render stops it all the same
    child = _alive(meta.get("child_pid"), meta.get("child_start_ticks"))
    if not (supervisor or child) or not _gate_busy(gate):
        return None
    return meta


def acquire_gate(label: str, *, gate: Optional[Path] = None) -> GateHandle:
    """Take the gate for one side job, or raise :class:`HeavyJobRefusedError` with the reason."""
    gate = gate if gate is not None else gate_path()
    gate.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(gate, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        lock_exclusive(fd, blocking=False)
    except BlockingIOError:
        os.close(fd)
        other = _read_json(gate)
        raise HeavyJobRefusedError(
            f"another heavy side job is running: {other.get('label') or '?'} "
            f"(pid {other.get('pid', '?')})",
            CAUSE_BUSY,
        ) from None
    found = why_not(gate)
    if found is not None:
        unlock(fd)
        os.close(fd)
        raise HeavyJobRefusedError(found[1], found[0])
    job_id = uuid.uuid4().hex
    _write_gate(fd, {"label": label, "job_id": job_id, "child_pid": None})
    return GateHandle(fd, gate, job_id)


def _write_gate(fd: int, extra: dict) -> None:
    pid = os.getpid()
    payload = {"owner": GATE_OWNER, "pid": pid, "start_ticks": start_ticks(pid),
               "acquired": _now(), **extra}  # fmt: skip
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, json.dumps(payload).encode("utf-8"))
    os.fsync(fd)


def release_gate(handle: Optional[GateHandle]) -> None:
    """Drop the gate. Never unlinks (the GPU lock's reason: one inode for every holder)."""
    if handle is None:
        return
    try:
        os.ftruncate(handle.fd, 0)
        os.lseek(handle.fd, 0, os.SEEK_SET)
        os.write(handle.fd, b"{}")
    except OSError:
        pass
    try:
        unlock(handle.fd)
    except OSError:
        pass
    try:
        os.close(handle.fd)
    except OSError:
        pass


def in_side_job() -> bool:
    """This process runs inside a supervised side job (its job id holds the gate now)."""
    mine = os.environ.get(JOB_ID_ENV, "")
    if not mine:
        return False
    holder = gate_holder()
    return holder is not None and holder.get("job_id") == mine


def read_retry_stop(path: Path) -> Optional[dict]:
    """The stop record at ``path`` when its side job was refused or stopped for a reason that
    passes (a render, low memory, another side job), else None. A stop by signal (a cancel)
    is not one: it is no reason to run the job again."""
    record = _read_json(path)
    if record.get("status") not in ("refused", "stopped", "killed"):
        return None
    return record if record.get("cause") in RETRY_CAUSES else None


def _record_stop(gate: Path, record: dict, stop_record: Optional[Path]) -> None:
    record = {**record, "at_epoch": time.time()}
    for path in filter(None, (_stop_file(gate), stop_record)):
        try:
            _write_json(path, record)
        except OSError as exc:
            logger.warning("Could not write the heavy-job stop record %s: %s", path, exc)


# ─── Running a side job ───────────────────────────────────────────────────


def _stop_group(proc: subprocess.Popen, grace: float) -> str:
    """SIGTERM the child's group, SIGKILL it after ``grace``: ``terminated`` or ``killed``."""
    try:
        terminate_group(proc)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.wait(timeout=grace)
        return "terminated"
    except subprocess.TimeoutExpired:
        pass
    try:
        kill_group(proc)
    except (ProcessLookupError, PermissionError, OSError):
        proc.kill()
    proc.wait()
    return "killed"


def run_supervised(
    argv: Sequence[str],
    *,
    label: str,
    env: Optional[dict] = None,
    gate: Optional[Path] = None,
    stop_record: Optional[Path] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Run ``argv`` as a heavy side job: the child's exit code, or :data:`EXIT_STOPPED` when
    it was refused or stopped (the reason is logged and written to the stop record)."""
    gate = gate if gate is not None else gate_path()
    if stop_record is None and os.environ.get(STOP_RECORD_ENV):
        stop_record = Path(os.environ[STOP_RECORD_ENV])
    try:
        handle = acquire_gate(label, gate=gate)
    except HeavyJobRefusedError as exc:
        logger.warning("Heavy side job %s refused: %s", label, exc)
        print(f"REFUSED (heavy side job {label}): {exc}", file=sys.stderr, flush=True)
        _record_stop(gate, {"label": label, "status": "refused", "cause": exc.cause,
                            "reason": str(exc), "at": _now()}, stop_record)  # fmt: skip
        return EXIT_STOPPED
    stop_reason: list[tuple[str, str]] = []
    previous: dict[int, Any] = {}

    def on_signal(signum: int, _frame: object) -> None:
        asked = _read_json(_preempt_file(gate))
        if asked.get("job_id") == handle.job_id:
            stop_reason.append((CAUSE_RENDER, f"a render started: {_holder_text(asked)}"))
        else:
            stop_reason.append((CAUSE_SIGNAL, f"stopped by signal {signum}"))

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            previous[sig] = signal.signal(sig, on_signal)
        except ValueError:  # not the main thread: the poll still catches a render
            pass
    child_env = {**(env if env is not None else os.environ), JOB_ID_ENV: handle.job_id}
    started = time.monotonic()
    try:
        # The child keeps the gate's descriptor: if this supervisor is killed outright, the
        # gate stays held (and the child findable) for as long as the child runs.
        keep = {"pass_fds": (handle.fd,)} if os.name != "nt" else {}
        proc = subprocess.Popen(list(argv), env=child_env, **popen_kwargs(), **keep)
        _write_gate(handle.fd, {"label": label, "job_id": handle.job_id, "child_pid": proc.pid,
                                "child_start_ticks": start_ticks(proc.pid)})  # fmt: skip
        logger.info("Heavy side job %s started (pid %d).", label, proc.pid)
        next_check = time.monotonic() + poll_s()
        while True:
            rc = proc.poll()
            if rc is not None:
                return rc
            found = stop_reason[0] if stop_reason else None
            if found is None and time.monotonic() >= next_check:
                found = why_not(gate, exclude_session=proc.pid)
                next_check = time.monotonic() + poll_s()
            if found is not None:
                cause, why = found
                how = _stop_group(proc, grace_s())
                record = {"label": label, "status": "stopped", "cause": cause, "reason": why,
                          "how": how, "ran_s": round(time.monotonic() - started, 1),
                          "at": _now()}  # fmt: skip
                logger.warning("Heavy side job %s stopped (%s): %s", label, how, why)
                print(f"STOPPED (heavy side job {label}, {how}): {why}", file=sys.stderr,
                      flush=True)  # fmt: skip
                _record_stop(gate, record, stop_record)
                return EXIT_STOPPED
            sleep(min(0.2, poll_s()))
    finally:
        release_gate(handle)
        for sig, old in previous.items():
            signal.signal(sig, old)


def ensure_supervised(label: str, argv: Optional[Sequence[str]] = None) -> None:
    """For a script: re-run this process under the gate and exit with its code, unless it
    already runs as a supervised side job. ``argv`` defaults to the interpreter and
    ``sys.argv``."""
    if in_side_job():
        return
    cmd = list(argv) if argv is not None else [sys.executable, *sys.argv]
    raise SystemExit(run_supervised(cmd, label=label))


# ─── A render claims ──────────────────────────────────────────────────────

#: this process's claims: path -> count, so nested claims (journal-day's CLI claim and a
#: day-reel GPU lock inside it) release the file only at the last release
_CLAIMS: dict[Path, int] = {}


def _holder_gone(gate: Path, holder: dict) -> bool:
    if not _gate_busy(gate):
        return True
    return not _alive(holder.get("pid"), holder.get("start_ticks")) and not _alive(
        holder.get("child_pid"), holder.get("child_start_ticks")
    )


def _wait_gate_free(gate: Path, holder: dict, until: float,
                    sleep: Callable[[float], None]) -> bool:  # fmt: skip
    while time.monotonic() < until:
        if _holder_gone(gate, holder):
            return True
        sleep(0.1)
    return _holder_gone(gate, holder)


def stop_side_job_for_render(
    label: str,
    *,
    gate: Optional[Path] = None,
    grace: Optional[float] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Optional[str]:
    """Stop the side job holding the gate, waiting at most ``grace``: what happened, or None
    when none ran. Never raises: a render goes on whatever happens here."""
    gate = gate if gate is not None else gate_path()
    grace = grace_s() if grace is None else grace
    try:
        holder = gate_holder(gate)
        if holder is None:
            return None
        pid, child = holder.get("pid"), holder.get("child_pid")
        _write_json(_preempt_file(gate), {"job_id": holder.get("job_id"), "pid": os.getpid(),
                                          "label": label, "at": _now()})  # fmt: skip
        logger.warning("Render %s is stopping heavy side job %s (pid %s).", label,
                       holder.get("label"), pid)  # fmt: skip
        supervised = _alive(pid, holder.get("start_ticks"))
        try:
            if supervised:
                os.kill(pid, signal.SIGTERM)
            elif isinstance(child, int) and child > 0:  # its supervisor is gone: stop it here
                signal_group_of(child, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        # the supervisor gives its child the same grace; allow a little more to reap it
        if _wait_gate_free(gate, holder, time.monotonic() + grace + 1.0, sleep):
            return f"stopped {holder.get('label')}"
        for target, sig in ((child, signal.SIGKILL), (pid, signal.SIGKILL)):
            if isinstance(target, int) and target > 0:
                try:
                    if target == child:  # the child leads its own group (popen_kwargs)
                        signal_group_of(target, sig)
                    else:
                        os.kill(target, sig)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
        _record_stop(gate, {"label": holder.get("label"), "status": "killed",
                            "cause": CAUSE_RENDER, "reason": f"a render started: {label} (pid {os.getpid()})",
                            "at": _now()}, None)  # fmt: skip
        return f"killed {holder.get('label')}"
    except Exception as exc:  # noqa: BLE001 -- a render must never fail here
        logger.warning("Could not stop the heavy side job for render %s: %s", label, exc)
        return None


def claim_for_render(label: Optional[str] = None, *, gate: Optional[Path] = None,
                     grace: Optional[float] = None) -> Optional[Path]:  # fmt: skip
    """Mark this process as a running render and stop any heavy side job first. Returns the
    claim to pass to :func:`release_render_claim`, or None (inside a side job, or when the
    claim could not be written). Never raises and never waits longer than the grace."""
    try:
        if in_side_job():
            return None  # this render is part of the side job holding the gate
        gate = gate if gate is not None else gate_path()
        pid = os.getpid()
        claim = _claims_dir(gate) / f"{pid}.json"
        if _CLAIMS.get(claim):
            _CLAIMS[claim] += 1
        else:
            _write_json(claim, {"pid": pid, "start_ticks": start_ticks(pid),
                                "label": label or "render", "claimed_at": _now()})  # fmt: skip
            _CLAIMS[claim] = 1
        stop_side_job_for_render(label or "render", gate=gate, grace=grace)
        return claim
    except Exception as exc:  # noqa: BLE001 -- a render must never fail here
        logger.warning("Could not claim the render box for %s: %s", label, exc)
        return None


def release_render_claim(claim: Optional[Path]) -> None:
    if claim is None:
        return
    count = _CLAIMS.get(claim, 0) - 1
    if count > 0:
        _CLAIMS[claim] = count
        return
    _CLAIMS.pop(claim, None)
    try:
        claim.unlink(missing_ok=True)
    except OSError:
        pass


def status(gate: Optional[Path] = None) -> dict:
    """Read-only: renders, the side job holding the gate, memory, settings, the last stop."""
    gate = gate if gate is not None else gate_path()
    return {
        "gate": str(gate),
        "renders": render_holders(gate),
        "side_job": gate_holder(gate),
        "free_mib": free_memory_mib(),
        "min_free_mib": min_free_mib(),
        "poll_s": poll_s(),
        "grace_s": grace_s(),
        "last_stop": _read_json(_stop_file(gate)) or None,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m gomoveshift.heavy_jobs",
        description="Run a heavy side job under the render gate (note 200).",
    )
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run", help="run CMD as a heavy side job")
    run.add_argument("--label", required=True, help="what the job is, for logs and records")
    run.add_argument("cmd", nargs=argparse.REMAINDER, help="-- CMD [ARGS...]")
    sub.add_parser("status", help="print renders, the side job and memory as JSON")
    args = parser.parse_args(argv)
    if args.action == "status":
        print(json.dumps(status(), indent=2, default=str))
        return 0
    cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    if not cmd:
        parser.error("run needs a command after --")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return run_supervised(cmd, label=args.label)


if __name__ == "__main__":
    sys.exit(main())
