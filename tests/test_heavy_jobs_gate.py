"""A heavy side job never runs while a render runs (note 199).

2026-12-06: a render failed with ffmpeg "Cannot allocate memory" while a side job held about
11 GB; that job checked free memory once, at its start. Each boundary test here fails against a
start-only check: the gate refuses a side job while a render runs, its watchdog stops a running
one when a render starts or memory falls under the headroom, a render stops it itself and never
waits longer than the grace, no render lets it run, and nothing a dead process left behind blocks
it. The source tests fail a CLI command, a ``python -m`` entry point, a heavy-library module or
a script that is not classified and wired through the gate."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import textwrap
import time
from argparse import Namespace
from pathlib import Path

import pytest

from gomoveshift import heavy_jobs as hj

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="process identities read /proc")

GRACE = 1.0
POLL = 0.1


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A render box of its own: GPU lock and gate under ``tmp_path``, fast poll, short grace,
    and no memory headroom unless a test sets one."""
    monkeypatch.setenv("GMS_GPU_LOCK_PATH", str(tmp_path / "gpu.lock"))
    monkeypatch.delenv(hj.GATE_PATH_ENV, raising=False)
    monkeypatch.delenv(hj.JOB_ID_ENV, raising=False)
    monkeypatch.delenv(hj.STOP_RECORD_ENV, raising=False)
    monkeypatch.setenv(hj.POLL_ENV, str(POLL))
    monkeypatch.setenv(hj.GRACE_ENV, str(GRACE))
    monkeypatch.setenv(hj.MIN_FREE_ENV, "0")
    monkeypatch.setattr(hj, "_CLAIMS", {})
    yield tmp_path
    for claim in list(hj._CLAIMS):
        hj.release_render_claim(claim)


def _gate(tmp_path: Path) -> Path:
    return tmp_path / hj.GATE_NAME


def _last_stop(tmp_path: Path) -> dict:
    return json.loads((tmp_path / f"{hj.GATE_NAME}.last-stop.json").read_text())


def _sleeper(seconds: float = 60) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"])


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _write_claim(tmp_path: Path, pid: int, ticks=None, label="drive Ireland") -> Path:
    claims = tmp_path / f"{hj.GATE_NAME}.renders"
    claims.mkdir(exist_ok=True)
    path = claims / f"{pid}.json"
    ticks = hj.start_ticks(pid) if ticks is None else ticks
    path.write_text(json.dumps({"pid": pid, "start_ticks": ticks, "label": label}))
    return path


def _child(tmp_path: Path, body: str) -> list[str]:
    script = tmp_path / "child.py"
    script.write_text(textwrap.dedent(body))
    return [sys.executable, str(script)]


def _wait_for(path: Path, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        assert time.monotonic() < deadline, f"{path} never appeared"
        time.sleep(0.05)


def _supervisor(tmp_path: Path, child_body: str, label: str = "voice test") -> subprocess.Popen:
    """``python -m gomoveshift.heavy_jobs run`` in its own process (a render signals it)."""
    cmd = [sys.executable, "-m", "gomoveshift.heavy_jobs", "run", "--label", label, "--",
           *_child(tmp_path, child_body)]  # fmt: skip
    return subprocess.Popen(cmd, env=dict(os.environ), stderr=subprocess.PIPE, text=True)


def _gone(pid: int) -> bool:
    return not hj._alive(pid)


# ─── Boundaries ───────────────────────────────────────────────────────────


def test_side_job_is_refused_while_a_render_runs(box):
    claim = hj.claim_for_render("drive Clonakilty")
    assert claim is not None and claim.exists()
    marker = box / "ran"
    rc = hj.run_supervised(
        _child(box, f"open({str(marker)!r}, 'w').write('x')"), label="voice test"
    )
    assert rc == hj.EXIT_STOPPED
    assert not marker.exists(), "the side job started while a render ran"
    stop = _last_stop(box)
    assert stop["status"] == "refused" and stop["cause"] == "render"
    assert "drive Clonakilty" in stop["reason"]


def test_render_holding_the_gpu_lock_refuses_a_side_job(box):
    from gomoveshift.pipeline import orchestrator_lock as olock

    fd, path = olock.acquire_gpu_lock(wait_s=0, path=box / "gpu.lock")
    try:
        assert hj.refusal(_gate(box)).startswith("a render is running")
        assert hj.run_supervised([sys.executable, "-c", "pass"], label="t") == hj.EXIT_STOPPED
    finally:
        olock.release_gpu_lock(fd, path)
    assert hj.refusal(_gate(box)) is None, "the claim outlived the GPU lock"


def test_no_render_lets_the_side_job_run(box):
    marker = box / "ran"
    rc = hj.run_supervised(
        _child(box, f"open({str(marker)!r}, 'w').write('x'); raise SystemExit(3)"), label="t"
    )
    assert rc == 3 and marker.exists()
    assert hj.gate_holder(_gate(box)) is None, "the gate stayed held after the job"


def test_render_starting_mid_job_stops_it_within_the_grace(box):
    marker = box / "started"
    sup = _supervisor(
        box,
        f"""
        import time
        open({str(marker)!r}, 'w').write('x')
        time.sleep(120)
    """,
    )
    try:
        _wait_for(marker)
        holder = hj.gate_holder(_gate(box))
        assert holder and holder["label"] == "voice test"
        began = time.monotonic()
        claim = hj.claim_for_render("drive Kinsale")
        waited = time.monotonic() - began
        assert claim is not None
        assert waited <= GRACE + 1.5, f"the render waited {waited:.1f}s on a side job"
        assert sup.wait(timeout=10) == hj.EXIT_STOPPED
        assert _gone(holder["child_pid"]), "the side job's child survived the render"
        stop = _last_stop(box)
        assert stop["status"] == "stopped" and stop["cause"] == "render"
        assert "drive Kinsale" in stop["reason"]
    finally:
        sup.kill()
        sup.wait()


def test_a_side_job_ignoring_sigterm_is_killed_after_the_grace(box):
    marker = box / "started"
    sup = _supervisor(
        box,
        f"""
        import signal, time
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        open({str(marker)!r}, 'w').write('x')
        time.sleep(120)
    """,
    )
    try:
        _wait_for(marker)
        child = hj.gate_holder(_gate(box))["child_pid"]
        began = time.monotonic()
        hj.claim_for_render("drive Dingle")
        assert time.monotonic() - began <= GRACE + 1.5
        assert sup.wait(timeout=10) == hj.EXIT_STOPPED
        assert _gone(child)
        assert _last_stop(box)["how"] == "killed"
    finally:
        sup.kill()
        sup.wait()


def test_a_hung_side_job_never_holds_a_render_past_the_grace(box):
    """Its supervisor ignores SIGTERM too: the render kills it and goes on."""
    gate = _gate(box)
    ready = box / "ready"
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            textwrap.dedent(f"""
        import json, os, signal, time, fcntl
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        fd = os.open({str(gate)!r}, os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ticks = open('/proc/self/stat').read().rsplit(')', 1)[1].split()[19]
        os.write(fd, json.dumps({{"owner": "heavy-job", "pid": os.getpid(),
            "start_ticks": int(ticks), "label": "stuck", "job_id": "x",
            "child_pid": None}}).encode())
        open({str(ready)!r}, 'w').write('x')
        time.sleep(120)
    """),
        ]
    )
    try:
        _wait_for(ready)
        began = time.monotonic()
        assert hj.claim_for_render("drive Cork") is not None
        assert time.monotonic() - began <= GRACE + 2.0
        holder.wait(timeout=5)
        assert hj.gate_holder(gate) is None
        assert _last_stop(box)["status"] == "killed"
    finally:
        holder.kill()
        holder.wait()


def test_a_side_job_whose_supervisor_was_killed_still_yields_to_a_render(box):
    """SIGKILL to the supervisor alone leaves its child running; the child still holds the gate,
    refuses a second side job, and a render stops it."""
    marker = box / "started"
    sup = _supervisor(
        box,
        f"""
        import time
        open({str(marker)!r}, 'w').write('x')
        time.sleep(120)
    """,
    )
    try:
        _wait_for(marker)
        child = hj.gate_holder(_gate(box))["child_pid"]
        sup.kill()
        sup.wait()
        assert hj._alive(child), "the child should outlive a killed supervisor"
        assert hj.gate_holder(_gate(box)) is not None
        assert hj.run_supervised([sys.executable, "-c", "pass"], label="second") == 75
        began = time.monotonic()
        hj.claim_for_render("drive Skibbereen")
        assert time.monotonic() - began <= GRACE + 1.5
        deadline = time.monotonic() + 5
        while hj._alive(child) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _gone(child), "the orphaned side job survived the render"
        assert hj.gate_holder(_gate(box)) is None
    finally:
        holder = hj.gate_holder(_gate(box))
        if holder and holder.get("child_pid"):
            from gomoveshift._process_group import signal_group_of

            signal_group_of(holder["child_pid"], 9)


def test_watchdog_stops_a_running_job_when_a_render_appears(box):
    """No signal from the render at all: the poll alone sees its claim and stops the job."""
    render = _sleeper()
    marker = box / "started"
    calls = {"n": 0}

    def sleep(seconds: float) -> None:
        calls["n"] += 1
        if marker.exists() and calls["n"] == 3:
            _write_claim(box, render.pid)
        time.sleep(seconds)

    try:
        began = time.monotonic()
        rc = hj.run_supervised(
            _child(
                box,
                f"""
            import time
            open({str(marker)!r}, 'w').write('x')
            time.sleep(120)
        """,
            ),
            label="whisper backfill",
            sleep=sleep,
        )
        assert rc == hj.EXIT_STOPPED
        assert time.monotonic() - began < 20
        stop = _last_stop(box)
        assert stop["cause"] == "render" and stop["how"] == "terminated"
    finally:
        render.kill()
        render.wait()


def test_memory_falling_under_the_headroom_mid_job_stops_it(box, monkeypatch):
    monkeypatch.setenv(hj.MIN_FREE_ENV, "4096")
    readings = iter([16000, 15000, 9000, 3000])
    monkeypatch.setattr(hj, "free_memory_mib", lambda: next(readings, 3000))
    rc = hj.run_supervised(
        _child(box, "import time; time.sleep(120)"), label="voice test", sleep=time.sleep
    )
    assert rc == hj.EXIT_STOPPED
    stop = _last_stop(box)
    assert stop["cause"] == "memory"
    assert "3000 MiB memory free, 4096 MiB must stay free" in stop["reason"]


def test_low_memory_refuses_a_side_job_before_it_starts(box, monkeypatch):
    monkeypatch.setenv(hj.MIN_FREE_ENV, "4096")
    monkeypatch.setattr(hj, "free_memory_mib", lambda: 1024)
    assert hj.run_supervised([sys.executable, "-c", "pass"], label="t") == hj.EXIT_STOPPED
    assert _last_stop(box)["cause"] == "memory"


def test_default_headroom_poll_and_grace(monkeypatch):
    for name in (hj.MIN_FREE_ENV, hj.POLL_ENV, hj.GRACE_ENV):
        monkeypatch.delenv(name, raising=False)
    assert (hj.min_free_mib(), hj.poll_s(), hj.grace_s()) == (4096, 2.0, 10.0)
    monkeypatch.setenv(hj.GRACE_ENV, "not a number")
    assert hj.grace_s() == 10.0


def test_one_side_job_at_a_time(box):
    marker = box / "started"
    sup = _supervisor(
        box,
        f"""
        import time
        open({str(marker)!r}, 'w').write('x')
        time.sleep(120)
    """,
        label="first",
    )
    try:
        _wait_for(marker)
        assert hj.run_supervised([sys.executable, "-c", "pass"], label="second") == 75
        stop = _last_stop(box)
        assert stop["cause"] == "busy" and "first" in stop["reason"]
    finally:
        sup.terminate()
        sup.wait(timeout=10)


def test_stale_claims_and_locks_from_dead_processes_never_block(box):
    dead = _dead_pid()
    claim = _write_claim(box, dead, ticks=123)
    reused = _write_claim(box, os.getpid(), ticks=1)  # a live pid, but not that process
    gpu = box / "gpu.lock"
    gpu.write_text(json.dumps({"owner": "gomoveshift", "pid": dead, "acquired": hj._now()}))
    share = box / "gpu.lock.share-0"
    share.write_text(json.dumps({"owner": "gomoveshift", "pid": os.getpid(),
                                 "acquired": "2000-01-01T00:00:00+00:00"}))  # fmt: skip
    _gate(box).write_text(json.dumps({"owner": "heavy-job", "pid": dead, "label": "old"}))
    assert hj.render_holders(_gate(box)) == []
    assert not claim.exists() and not reused.exists(), "dead claims were not pruned"
    assert hj.run_supervised([sys.executable, "-c", "pass"], label="t") == 0


def test_a_live_gpu_lock_holder_of_this_pipeline_is_a_render(box):
    (box / "gpu.lock").write_text(json.dumps({"owner": "gomoveshift", "pid": os.getpid(),
                                              "acquired": hj._now()}))  # fmt: skip
    assert hj.render_holders(_gate(box))
    (box / "gpu.lock").write_text(json.dumps({"owner": "local-agent", "pid": os.getpid(),
                                              "acquired": hj._now()}))  # fmt: skip
    assert hj.render_holders(_gate(box)) == [], "local inference is not a render"


def test_a_render_inside_a_side_job_does_not_stop_its_own_job(box, monkeypatch):
    handle = hj.acquire_gate("photos sort", gate=_gate(box))
    try:
        monkeypatch.setenv(hj.JOB_ID_ENV, handle.job_id)
        assert hj.in_side_job()
        assert hj.claim_for_render("nested encode") is None
        assert hj.gate_holder(_gate(box))["job_id"] == handle.job_id
    finally:
        hj.release_gate(handle)


def test_nested_claims_release_at_the_last_release(box):
    outer = hj.claim_for_render("journal-day")
    inner = hj.claim_for_render("day reel")
    assert outer == inner
    hj.release_render_claim(inner)
    assert outer.exists()
    hj.release_render_claim(outer)
    assert not outer.exists()


def test_acquire_gpu_lock_stops_a_running_side_job(box):
    from gomoveshift.pipeline import orchestrator_lock as olock

    marker = box / "started"
    sup = _supervisor(
        box,
        f"""
        import time
        open({str(marker)!r}, 'w').write('x')
        time.sleep(120)
    """,
    )
    try:
        _wait_for(marker)
        began = time.monotonic()
        fd, path = olock.acquire_gpu_lock(wait_s=0, path=box / "gpu.lock", label="day reel")
        try:
            assert time.monotonic() - began <= GRACE + 1.5
            assert sup.wait(timeout=10) == hj.EXIT_STOPPED
        finally:
            olock.release_gpu_lock(fd, path)
    finally:
        sup.kill()
        sup.wait()


def test_a_refused_gpu_lock_drops_its_claim(box):
    from gomoveshift.pipeline import orchestrator_lock as olock

    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            textwrap.dedent(f"""
        import json, os, time, fcntl
        fd = os.open({str(box / "gpu.lock")!r}, os.O_RDWR | os.O_CREAT)
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, json.dumps({{"owner": "local-agent", "pid": os.getpid()}}).encode())
        open({str(box / "held")!r}, 'w').write('x')
        time.sleep(60)
    """),
        ]
    )
    try:
        _wait_for(box / "held")
        with pytest.raises(olock.GpuLockBusyError):
            olock.acquire_gpu_lock(wait_s=0, path=box / "gpu.lock")
        assert hj._live_claims(_gate(box)) == []
    finally:
        holder.kill()
        holder.wait()


# ─── Wiring ───────────────────────────────────────────────────────────────


def test_cli_runs_a_side_command_under_the_gate_and_claims_for_a_render(box, monkeypatch):
    from gomoveshift import cli, release_guard

    monkeypatch.setattr(release_guard, "main_gate", lambda args: None)
    seen: dict = {}

    def fake_run(argv, *, label, **_):
        seen["run"] = (argv, label)
        return 75

    monkeypatch.setattr(hj, "run_supervised", fake_run)
    monkeypatch.setattr(sys, "argv", ["gomoveshift", "photos", "fetch-models"])
    assert cli.main() == 75
    assert seen["run"][1] == "photos fetch-models"
    assert seen["run"][0][1:] == ["-m", "gomoveshift", "photos", "fetch-models"]

    claimed: list = []
    monkeypatch.setattr(hj, "claim_for_render", lambda label=None, **_: claimed.append(label))
    monkeypatch.setattr(cli, "_COMMAND_MAP", {**cli._COMMAND_MAP, "pipeline": lambda a, c: 0})
    monkeypatch.setattr(sys, "argv", ["gomoveshift", "pipeline", str(box), "-p", "mon"])
    assert cli.main() == 0
    assert claimed == ["pipeline"]


@pytest.mark.parametrize(
    ("argv", "kind"),
    [
        (["photos", "sort", "/x"], "side"),
        (["photos", "--verbose", "night", "--project", "p"], "side"),
        (["photos", "generate"], "light"),
        (["photos", "reel"], "render"),
        (["review-set", "render", "x"], "side"),
        (["review-set", "scan", "x"], "light"),
        (["route-story-film", "x"], "render"),
        (["drive", "/src"], "gpu-render"),
        (["dispatch-queue"], "light"),
    ],
)
def test_argv_kind(argv, kind):
    assert hj.argv_kind(argv) == kind


def test_host_worker_runs_a_side_job_without_the_gpu_lock(tmp_path):
    from gomoveshift.hostworker import worker as worker_mod

    assert worker_mod._is_side_job([sys.executable, "-m", "gomoveshift", "photos", "sort", "x"])
    assert not worker_mod._is_side_job([sys.executable, "-m", "gomoveshift", "photos", "generate"])


def _launch_spec(tmp_path: Path, argv: list[str], **extra) -> tuple[Path, str]:
    spool = tmp_path / "spool"
    (spool / "jobs").mkdir(parents=True)
    (spool / "logs").mkdir()
    spec = {"argv": argv, "env": dict(os.environ), "log": str(spool / "logs" / "j.log"),
            "lock_path": str(tmp_path / "gpu.lock"), "take_lock": False, "side_job": True,
            "lock_wait_s": 0.2, **extra}  # fmt: skip
    (spool / "jobs" / "j.launch.json").write_text(json.dumps(spec))
    return spool, "j"


def test_launcher_puts_a_side_job_stopped_for_a_render_back_in_pending(box):
    from gomoveshift.hostworker import launch

    body = textwrap.dedent("""
        import json, os
        path = os.environ["GMS_HEAVY_JOB_STOP_RECORD"]
        json.dump({"status": "stopped", "cause": "render", "reason": "a render started"},
                  open(path, "w"))
        raise SystemExit(75)
    """)
    spool, job = _launch_spec(box, [sys.executable, "-c", body])
    launch.main([str(spool), job])
    record = json.loads((spool / "jobs" / "j.exit.json").read_text())
    assert record["waiting"] == "heavy side job stopped: a render started"
    assert record["exit_code"] is None


def test_launcher_does_not_rerun_a_side_job_cancelled_by_signal(box):
    from gomoveshift.hostworker import launch

    body = textwrap.dedent("""
        import json, os
        json.dump({"status": "stopped", "cause": "signal", "reason": "stopped by signal 15"},
                  open(os.environ["GMS_HEAVY_JOB_STOP_RECORD"], "w"))
        raise SystemExit(75)
    """)
    spool, job = _launch_spec(box, [sys.executable, "-c", body])
    launch.main([str(spool), job])
    record = json.loads((spool / "jobs" / "j.exit.json").read_text())
    assert "waiting" not in record and record["exit_code"] == 75


def test_launcher_waits_out_a_render_before_starting_a_side_job(box):
    from gomoveshift.hostworker import launch

    hj.claim_for_render("drive Bantry")
    marker = box / "ran"
    spool, job = _launch_spec(box, [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('x')"])
    launch.main([str(spool), job])
    record = json.loads((spool / "jobs" / "j.exit.json").read_text())
    assert record["waiting"].startswith("heavy side job held for a render: a render is running")
    assert not marker.exists()


def test_night_worker_relaunch_after_a_render_stop_is_a_wait_not_a_crash(tmp_path):
    from gomoveshift.console import night_workers

    path = night_workers._heavy_stop_path(tmp_path, "milky-way")
    path.write_text(json.dumps({"status": "stopped", "cause": "render", "at_epoch": 10.0}))
    assert hj.read_retry_stop(path)["cause"] == "render"
    path.write_text(json.dumps({"status": "stopped", "cause": "signal", "at_epoch": 10.0}))
    assert hj.read_retry_stop(path) is None


# ─── Source gates ─────────────────────────────────────────────────────────


def _parser_commands() -> list:
    from gomoveshift.cli.parser import _build_parser

    def sub_choices(parser) -> dict:
        for action in parser._actions:
            if action.__class__.__name__ == "_SubParsersAction":
                return action.choices
        return {}

    keys: list = []
    for word, sub in sub_choices(_build_parser()).items():
        if word in hj._SUBCOMMAND_DEST:
            keys.extend((word, name) for name in sub_choices(sub))
        else:
            keys.append(word)
    return keys


def test_every_cli_command_is_classified_exactly_once():
    """A new command (or photos / review-set subcommand) fails here until it says whether it
    is a render, a heavy side job or light."""
    sets = {
        "GPU_LOCK_RENDERS": hj.GPU_LOCK_RENDERS,
        "RENDER_COMMANDS": hj.RENDER_COMMANDS,
        "SIDE_JOB_COMMANDS": hj.SIDE_JOB_COMMANDS,
        "LIGHT_COMMANDS": hj.LIGHT_COMMANDS,
    }
    commands = _parser_commands()
    assert ("photos", "night") in commands and "drive" in commands
    problems = []
    for key in commands:
        word = key[0] if isinstance(key, tuple) else key
        homes = [name for name, s in sets.items() if key in s or word in s]
        if len(homes) != 1:
            problems.append(f"{key!r}: in {homes or 'no set'}")
    listed = set().union(*sets.values()) - {("photos", None)}
    known = set(commands) | {k[0] for k in commands if isinstance(k, tuple)}
    problems += [f"{k!r}: listed but no such command" for k in listed if k not in known]
    assert not problems, "classify each in gomoveshift/heavy_jobs.py:\n" + "\n".join(problems)


def test_every_side_command_goes_through_the_gate_in_cli_main():
    src = (ROOT / "gomoveshift" / "cli" / "__init__.py").read_text()
    body = ast.get_source_segment(src, next(
        n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "main"
    ))  # fmt: skip
    assert "heavy_jobs.run_supervised(" in body and "heavy_jobs.claim_for_render(" in body
    assert body.index("run_supervised") < body.index("_dispatch(args)")
    assert "release_render_claim" in body


def test_acquire_gpu_lock_claims_for_a_render():
    from gomoveshift.pipeline import orchestrator_lock as olock

    src = Path(olock.__file__).read_text()
    fn = next(n for n in ast.parse(src).body
              if isinstance(n, ast.FunctionDef) and n.name == "acquire_gpu_lock")  # fmt: skip
    assert "heavy_jobs.claim_for_render(" in ast.get_source_segment(src, fn)
    release = next(n for n in ast.parse(src).body
                   if isinstance(n, ast.FunctionDef) and n.name == "release_gpu_lock")  # fmt: skip
    assert "release_render_claim" in ast.get_source_segment(src, release)


def _main_block(tree: ast.Module) -> list[ast.stmt]:
    for node in tree.body:
        if (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name)
            and node.test.left.id == "__name__"
        ):
            return node.body
    return []


def _calls(stmts: list[ast.stmt]) -> set[str]:
    names = set()
    for stmt in stmts:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Call):
                fn = node.func
                names.add(fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", ""))
    return names


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def test_every_python_m_entry_point_is_classified_and_wired():
    problems = []
    seen = set()
    for path in sorted((ROOT / "gomoveshift").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        block = _main_block(tree)
        if not block:
            continue
        rel = _rel(path)
        seen.add(rel)
        kind = hj.MODULE_ENTRY_POINTS.get(rel)
        if kind is None:
            problems.append(f"{rel}: a __main__ entry point not in MODULE_ENTRY_POINTS")
        elif kind == "render" and "claim_for_render" not in _calls(block):
            problems.append(f"{rel}: a render entry point that never calls claim_for_render")
        elif kind == "side" and not {"ensure_supervised", "run_supervised"} & _calls(block):
            problems.append(f"{rel}: a side-job entry point that never calls ensure_supervised")
    problems += [f"{m}: listed but has no __main__ block" for m in
                 set(hj.MODULE_ENTRY_POINTS) - seen]  # fmt: skip
    assert not problems, "\n".join(problems)


def _heavy_imports(tree: ast.Module) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found & hj.HEAVY_LIBRARIES


def test_every_heavy_library_module_is_classified():
    """A module that newly imports torch, onnxruntime, whisper, rawpy... fails here until it is
    listed with the kind of command that reaches it."""
    problems = []
    seen = set()
    for path in sorted((ROOT / "gomoveshift").rglob("*.py")):
        if _heavy_imports(ast.parse(path.read_text(encoding="utf-8"))):
            rel = _rel(path)
            seen.add(rel)
            if rel not in hj.HEAVY_LIBRARY_MODULES:
                problems.append(f"{rel}: imports a heavy library; add it to HEAVY_LIBRARY_MODULES")
    problems += [f"{m}: listed but imports no heavy library" for m in
                 set(hj.HEAVY_LIBRARY_MODULES) - seen]  # fmt: skip
    assert not problems, "\n".join(problems)


#: heavy scripts not yet gated, each with why: the list only shrinks (a listed script that is
#: gated, or gone, fails until its line is deleted). A change under ``tools/`` waits for the
#: owner's enforcement-maintenance approval, so it lands in its own change.
_SCRIPTS_PENDING = {
    "tools/export_realesrgan_onnx.py": "one-off manual export; gating it changes tools/",
}


def test_every_heavy_script_runs_under_the_gate():
    """A script in tools/ or bin/ that imports a heavy library is a side job: its __main__
    block re-runs it under the gate."""
    problems = []
    ungated = set()
    for folder in ("tools", "bin"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            if "tests" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            block = _main_block(tree)
            if block and _heavy_imports(tree) and "ensure_supervised" not in _calls(block):
                ungated.add(_rel(path))
    problems += [f"{p}: heavy script without ensure_supervised" for p in
                 sorted(ungated - set(_SCRIPTS_PENDING))]  # fmt: skip
    problems += [f"{p}: gated or gone; delete its _SCRIPTS_PENDING line" for p in
                 sorted(set(_SCRIPTS_PENDING) - ungated)]  # fmt: skip
    assert not problems, "\n".join(problems)


def test_command_kind_reads_parsed_args():
    assert hj.command_kind(Namespace(command="photos", photos_command="astro")) == "side"
    assert hj.command_kind(Namespace(command="journal-day")) == "render"
    assert hj.command_label(Namespace(command="photos", photos_command="astro")) == "photos astro"


def test_status_is_read_only(box):
    before = sorted(p.name for p in box.iterdir())
    info = hj.status(_gate(box))
    assert info["renders"] == [] and info["side_job"] is None
    assert info["min_free_mib"] == 0
    assert sorted(p.name for p in box.iterdir() if p.name != hj.GATE_NAME) == [
        n for n in before if n != hj.GATE_NAME
    ]
