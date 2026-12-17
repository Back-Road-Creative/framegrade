"""A queued host job runs the framegrade installed when it starts, never one captured
when it was queued.

2026-12-06 16:02: render jobs queued on the host worker carried the worker's own
interpreter (``<svc>/.releases/<id>/.venv/bin/python``, fixed when the worker started)
in their launch spec. A deploy moved ``<svc>/.release`` on; the jobs that started after
it (one waiting for the GPU lock, one claimed by a worker started before the deploy)
ran the replaced release, and the render gate (``release_guard``, rule two: the
installed commit must be main's head) refused every one of them for code already gone.

The launch spec now names no interpreter and the launcher resolves the service's
current release (``runtime.current_release``) right before it starts the job.
"""

from __future__ import annotations

import ast
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from gomoveshift.hostworker import HostWorker
from gomoveshift.hostworker import launch as launch_mod
from gomoveshift.hostworker.runtime import current_release, job_args

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "gomoveshift"

V1, V2 = "1" * 40, "2" * 40  # the commits the two releases were installed from


# -- the service tree ----------------------------------------------------------------


def _release(svc: Path, name: str, version: str, commit: str) -> Path:
    """``<svc>/.releases/<name>`` with a ``.venv/bin/python`` that runs this test's
    interpreter and says which release it is (``GMS_TEST_RELEASE``)."""
    rel = svc / ".releases" / name
    bin_dir = rel / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    python = bin_dir / "python"
    python.write_text(f'#!/bin/sh\nGMS_TEST_RELEASE={name} exec "{sys.executable}" "$@"\n')
    python.chmod(0o755)
    (rel / "lib" / "site-packages").mkdir(parents=True)  # what makes it a release install
    (rel / "installed.json").write_text(json.dumps({"version": version, "commit": commit}))
    return rel


def _point(svc: Path, name: str) -> None:
    """What a deploy (or a rollback) does: ``<svc>/.release`` names another release."""
    link = svc / ".release"
    tmp = svc / ".release.tmp"
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(Path(".releases") / name)
    os.replace(tmp, link)


@pytest.fixture
def svc(tmp_path):
    svc = tmp_path / "svc"
    _release(svc, "v1", "0.3.1", V1)
    _release(svc, "v2", "0.3.2", V2)
    _point(svc, "v1")
    return svc


def _python(svc: Path, name: str) -> str:
    return str(svc / ".releases" / name / ".venv" / "bin" / "python")


# -- current_release -----------------------------------------------------------------


def test_a_release_interpreter_resolves_to_the_release_current_now(svc):
    for current in ("v1", "v2"):
        _point(svc, current)
        python, cwd = current_release(_python(svc, "v1"))
        assert Path(cwd) == Path(os.path.realpath(svc)) / ".releases" / current
        assert python == str(Path(cwd) / ".venv" / "bin" / "python")


def test_a_worker_started_from_the_tree_resolves_the_current_release(svc):
    tree = svc / ".venv" / "bin"
    tree.mkdir(parents=True)
    (tree / "python").symlink_to(sys.executable)
    _point(svc, "v2")
    python, cwd = current_release(str(tree / "python"))
    assert Path(cwd) == Path(os.path.realpath(svc)) / ".releases" / "v2"
    assert python == str(Path(cwd) / ".venv" / "bin" / "python")


def test_the_interpreters_own_name_is_kept(svc):
    for name in ("v1", "v2"):
        alias = svc / ".releases" / name / ".venv" / "bin" / "python3"
        alias.symlink_to("python")
    _point(svc, "v2")
    python, _ = current_release(str(svc / ".releases" / "v1" / ".venv" / "bin" / "python3"))
    assert python.endswith(os.path.join(".releases", "v2", ".venv", "bin", "python3"))


@pytest.mark.parametrize(
    "case", ["dev checkout", "no .release", ".release outside .releases", "no interpreter"]
)
def test_anything_else_runs_where_it_is(svc, tmp_path, monkeypatch, case):
    monkeypatch.chdir(tmp_path)
    exe = _python(svc, "v1")
    if case == "dev checkout":
        exe = "/opt/py/bin/python3"
    elif case == "no .release":
        (svc / ".release").unlink()
    elif case == ".release outside .releases":
        elsewhere = _release(tmp_path / "other", "v9", "9.9.9", "9" * 40)
        (svc / ".release").unlink()
        (svc / ".release").symlink_to(elsewhere)
    else:
        (svc / ".releases" / "v2" / ".venv" / "bin" / "python").unlink()
        _point(svc, "v2")
    assert current_release(exe) == (exe, str(tmp_path))


def test_the_default_is_this_process_interpreter(svc, monkeypatch):
    monkeypatch.setattr(sys, "executable", _python(svc, "v1"))
    _point(svc, "v2")
    assert Path(current_release()[1]).name == "v2"


# -- job_args (and specs an older worker wrote) --------------------------------------


def test_a_spec_names_its_arguments_only():
    assert job_args({"args": ["-m", "gomoveshift", "drive", "/x"]}) == [
        "-m",
        "gomoveshift",
        "drive",
        "/x",
    ]


def test_an_older_specs_interpreter_is_dropped_never_run():
    spec = {"argv": ["/srv/svc/.releases/gone/.venv/bin/python", "-m", "gomoveshift", "drive"]}
    assert job_args(spec) == ["-m", "gomoveshift", "drive"]


@pytest.mark.parametrize(
    "spec",
    [{}, {"args": []}, {"args": "x"}, {"args": [1]}, {"argv": ["/py"]}, {"argv": "x"}],
)
def test_a_spec_with_nothing_to_run_is_refused(spec):
    with pytest.raises(ValueError):
        job_args(spec)


# -- the boundaries ------------------------------------------------------------------

# The child: the render gate exactly as a render command meets it, on whichever
# release it was started in (its cwd), against main as the test sets it.
_GATE = r"""
import json, os, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from gomoveshift import release_guard

here = Path.cwd()
info = json.loads((here / "installed.json").read_text())
main = json.loads(os.environ["GMS_TEST_MAIN"])
now = datetime.now(timezone.utc)
why = release_guard.refusal(
    "render",
    installed=info["version"],
    package_dir=here / "lib" / "site-packages",
    state_fn=lambda: (main["latest"], {main["latest"]: now - timedelta(minutes=5)}),
    head_fn=lambda: (main["head"], {}),
    commit_fn=lambda: info["commit"],
    clock=lambda: now,
)
print("RAN", os.environ.get("GMS_TEST_RELEASE"), here.name)
if why:
    print("REFUSED", why)
    sys.exit(release_guard.EXIT_REFUSED)
print("RENDERED")
"""


@pytest.fixture
def spool(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(ROOT))  # the wrapper interpreters import this tree
    previous = signal.getsignal(signal.SIGTERM)
    yield tmp_path / "spool"
    signal.signal(signal.SIGTERM, previous)


def _queue(spool: Path, tmp_path: Path, monkeypatch, *, main: str, latest: str) -> str:
    """Queue a route-story-film render through the worker (its launch spec, as written
    for the launcher), started nothing."""
    monkeypatch.setenv("GMS_TEST_MAIN", json.dumps({"head": main, "latest": latest}))
    spawned: list = []
    worker = HostWorker(
        spool,
        gpu_checker=lambda: None,
        lock_path=tmp_path / "gpu.lock",
        runner="detached",
        spawn=lambda cmd, **kw: spawned.append(cmd),
        child_argv=lambda argv: [sys.executable, "-c", _GATE],
    )
    worker._launch(
        "j1", [sys.executable, "-m", "gomoveshift", "route-story-film", "x"], {}, take_lock=False
    )
    assert spawned and spawned[0][1:4] == ["-m", "gomoveshift.hostworker.launch", str(spool)]
    return "j1"


def _start(spool: Path, job: str, release) -> tuple[dict, str]:
    assert launch_mod.main([str(spool), job], release=release) == 0
    exit_record = json.loads((spool / "jobs" / f"{job}.exit.json").read_text())
    log = spool / "logs" / f"{job}.log"
    return exit_record, log.read_text() if log.exists() else ""


def test_a_job_queued_on_v1_starts_on_v2_and_passes_the_gate(svc, spool, tmp_path, monkeypatch):
    """Queued while v1 was current (by a worker running v1), main and the install
    then move to v2: it starts on v2, and v2 is main's head, so it renders."""
    job = _queue(spool, tmp_path, monkeypatch, main=V2, latest="0.3.2")
    spec = json.loads((spool / "jobs" / f"{job}.launch.json").read_text())
    _point(svc, "v2")  # the deploy, while the job waits
    done, log = _start(spool, job, lambda: current_release(_python(svc, "v1")))
    assert done == {"exit_code": 0, "error": None}, log
    assert "RAN v2 v2" in log and "RENDERED" in log
    assert f"running on {os.path.realpath(svc)}/.releases/v2/.venv/bin/python" in log
    assert "argv" not in spec and spec["args"] == ["-c", _GATE]


def test_the_same_job_started_on_v1_would_have_been_refused(svc, spool, tmp_path, monkeypatch):
    """The failure this fixes: the gate refuses v1 once main is v2."""
    job = _queue(spool, tmp_path, monkeypatch, main=V2, latest="0.3.2")
    spec_path = spool / "jobs" / f"{job}.launch.json"
    old = json.loads(spec_path.read_text())
    old["argv"] = [_python(svc, "v1"), *old.pop("args")]  # the spec the old worker wrote
    spec_path.write_text(json.dumps(old))
    proc = subprocess.run(
        old["argv"], cwd=svc / ".releases" / "v1", env=old["env"], capture_output=True, text=True
    )
    assert proc.returncode == 75 and "RAN v1 v1" in proc.stdout and "REFUSED" in proc.stdout


def test_a_job_queued_on_v2_with_the_install_still_v1_is_refused(svc, spool, tmp_path, monkeypatch):
    """Queued by a worker running v2 (main is v2) while the install is v1 (rolled back,
    or not installed yet): it starts on v1, the install, and the gate refuses it.
    That refusal is correct: nothing renders on code behind main."""
    _point(svc, "v1")
    job = _queue(spool, tmp_path, monkeypatch, main=V2, latest="0.3.2")
    done, log = _start(spool, job, lambda: current_release(_python(svc, "v2")))
    assert done == {"exit_code": 75, "error": None}, log
    assert "RAN v1 v1" in log and "REFUSED" in log and "RENDERED" not in log


def test_an_older_spec_with_a_stored_interpreter_runs_on_the_current_release(
    svc, spool, tmp_path, monkeypatch
):
    """A spec an older worker wrote before this change (``argv`` with its interpreter,
    here one whose release is gone) is migrated at start: its interpreter is ignored."""
    job = _queue(spool, tmp_path, monkeypatch, main=V2, latest="0.3.2")
    spec_path = spool / "jobs" / f"{job}.launch.json"
    old = json.loads(spec_path.read_text())
    old["argv"] = ["/srv/gms/.releases/deleted/.venv/bin/python", *old.pop("args")]
    spec_path.write_text(json.dumps(old))
    _point(svc, "v2")
    done, log = _start(spool, job, lambda: current_release(_python(svc, "v1")))
    assert done == {"exit_code": 0, "error": None}, log
    assert "RAN v2 v2" in log and "deleted" not in log


def test_a_spec_with_nothing_to_run_records_an_error_and_runs_nothing(
    svc, spool, tmp_path, monkeypatch
):
    job = _queue(spool, tmp_path, monkeypatch, main=V2, latest="0.3.2")
    spec_path = spool / "jobs" / f"{job}.launch.json"
    old = json.loads(spec_path.read_text())
    old.pop("args")
    old["argv"] = [_python(svc, "v1")]
    spec_path.write_text(json.dumps(old))
    started = []
    done, _ = _start(spool, job, lambda: started.append(1) or current_release(_python(svc, "v1")))
    assert done["exit_code"] is None and "could not start" in done["error"] and not started


def test_the_release_is_resolved_after_the_wait_for_the_gpu_lock(svc, spool, tmp_path, monkeypatch):
    """The window that hit the PC: a render waits for the lock, a deploy lands
    meanwhile. The release is read once the lock is held, not before."""
    job = _queue(spool, tmp_path, monkeypatch, main=V2, latest="0.3.2")
    spec_path = spool / "jobs" / f"{job}.launch.json"
    spec = json.loads(spec_path.read_text())
    spec["take_lock"] = True
    spec_path.write_text(json.dumps(spec))
    order: list = []
    real = launch_mod.acquire_gpu_lock

    def acquire(**kw):
        order.append("lock")
        got = real(**kw)
        _point(svc, "v2")  # the deploy lands while the job waited
        return got

    monkeypatch.setattr(launch_mod, "acquire_gpu_lock", acquire)

    def release():
        order.append("release")
        return current_release(_python(svc, "v1"))

    done, log = _start(spool, job, release)
    assert order == ["lock", "release"]
    assert done == {"exit_code": 0, "error": None}, log
    assert "RAN v2 v2" in log


# -- console reruns ------------------------------------------------------------------


def test_a_rerun_runs_the_stored_arguments_under_this_interpreter():
    from gomoveshift.console import jobs

    stored = ["/old/image/.venv/bin/python", "-m", "gomoveshift", "drive", "/x"]
    assert jobs.current_argv(stored) == [sys.executable, "-m", "gomoveshift", "drive", "/x"]
    jobs._validate_argv(jobs.current_argv(stored))
    odd = ["/bin/sh", "-c", "x", "y"]
    assert jobs.current_argv(odd) == odd  # left for _validate_argv to refuse
    with pytest.raises(ValueError):
        jobs._validate_argv(jobs.current_argv(odd))


# -- the code gate -------------------------------------------------------------------

_INTERPRETER = {"executable", "__version__"}  # sys.executable, gomoveshift.__version__
_INTERPRETER_KEY = ("python", "interpreter", "executable", "venv", "version")
# Every module that writes a queued job record: the host spool request, the launch spec.
_JOB_RECORD_WRITERS = [
    PKG / "hostworker" / "worker.py",
    PKG / "hostworker" / "launch.py",
    PKG / "hostworker" / "runtime.py",
    PKG / "console" / "hostspool.py",
    PKG / "health" / "resume.py",
]
#: Records that keep an interpreter no reader runs: (file, key) -> what drops it.
_STORED_NEVER_RUN = {
    # resume.json: heal rebinds to the code root's service venv when it relaunches
    # (heal.bind_to_code_root, test_health_heal::
    # test_resume_runs_code_root_interpreter_not_the_recipe_writers) and from_recipe
    # keeps argv[3:] only.
    ("resume.py", "argv"): "heal.bind_to_code_root / from_recipe drop argv[0]",
}


def _names(node: ast.AST) -> set[str]:
    return {
        n.attr if isinstance(n, ast.Attribute) else n.id
        for n in ast.walk(node)
        if isinstance(n, (ast.Attribute, ast.Name))
    }


def _record_problems(path: Path) -> list[str]:
    """Each dict literal written as a job record that keeps an interpreter, a venv or a
    framegrade version: a key named for one, or a value taken from ``sys.executable``
    or ``__version__``."""
    tree = ast.parse(path.read_text())
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values):
            name = key.value if isinstance(key, ast.Constant) and isinstance(key.value, str) else ""
            if any(word in name.lower() for word in _INTERPRETER_KEY):
                found.append(f"{path.name}:{node.lineno} key {name!r}")
            if _names(value) & _INTERPRETER:
                found.append(
                    f"{path.name}:{node.lineno} {name!r} keeps {sorted(_names(value) & _INTERPRETER)}"
                )
    return found


def test_no_queued_job_record_keeps_an_interpreter_or_a_framegrade_version():
    problems = [
        p
        for path in _JOB_RECORD_WRITERS
        for p in _record_problems(path)
        if not any(p.startswith(f"{f}:") and f" {k!r} keeps" in p for f, k in _STORED_NEVER_RUN)
    ]
    assert not problems, (
        "a queued job record keeps what runs it; resolve the interpreter when the job "
        f"starts (hostworker.runtime.current_release): {problems}"
    )


def test_the_records_that_keep_an_interpreter_never_run_it():
    """The exceptions are still there (else drop them) and their readers still drop it."""
    from gomoveshift.health import heal

    for (name, key), _why in _STORED_NEVER_RUN.items():
        path = next(p for p in _JOB_RECORD_WRITERS if p.name == name)
        assert any(f" {key!r} keeps" in p for p in _record_problems(path)), (name, key)
    bound, _ = heal.bind_to_code_root(
        ROOT / "nowhere", ["/old/.venv/bin/python", "-m", "gomoveshift", "drive"]
    )
    assert bound is None or bound[0] != "/old/.venv/bin/python"
    source = (PKG / "cli" / "from_recipe.py").read_text()
    assert "return [*recipe_argv[3:], *overrides]" in source


def test_the_code_gate_catches_a_stored_interpreter(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text(
        "import sys, gomoveshift\n"
        "spec = {'argv': [sys.executable, '-m', 'gomoveshift'], 'env': {}}\n"
        "row = {'framegrade_version': gomoveshift.__version__}\n"
        "req = {'venv': '/srv/svc/.venvs/current'}\n"
    )
    assert len(_record_problems(bad)) == 4  # argv value, the version key and value, venv


def _call_name(node: ast.Call) -> str:
    f = node.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")


def test_the_launcher_runs_what_it_resolves_at_start_not_what_the_spec_says():
    tree = ast.parse((PKG / "hostworker" / "launch.py").read_text())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    popens = [n for n in ast.walk(main) if isinstance(n, ast.Call) and _call_name(n) == "Popen"]
    assert len(popens) == 1
    run = popens[0].args[0]
    assert isinstance(run, ast.List) and isinstance(run.elts[0], ast.Name), ast.dump(run)
    resolved = run.elts[0].id
    binds = [
        n
        for n in ast.walk(main)
        if isinstance(n, ast.Assign)
        and isinstance(n.targets[0], ast.Tuple)
        and isinstance(n.targets[0].elts[0], ast.Name)
        and n.targets[0].elts[0].id == resolved
    ]
    assert binds and all(
        isinstance(b.value, ast.Call) and _call_name(b.value) == "release" for b in binds
    ), "the job's interpreter must come from release() when it starts"
    assert "spec" not in _names(run), "the launcher runs an interpreter the spec named"
    assert any(kw.arg == "cwd" for kw in popens[0].keywords), "the job runs in its release"


def test_a_console_rerun_never_reuses_the_stored_interpreter():
    tree = ast.parse((PKG / "console" / "app.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node) == "launch" and len(node.args) >= 3:
            argv = node.args[2]
            stored = isinstance(argv, ast.Subscript) and isinstance(argv.slice, ast.Constant)
            assert not (stored and argv.slice.value == "argv"), (
                f"app.py:{node.lineno} reruns a stored argv as it is; use jobs.current_argv"
            )
