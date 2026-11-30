"""tools/check_cleanliness_ci.py: what counts as a PR's enforcement change."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "check_cleanliness_ci", ROOT / "tools" / "check_cleanliness_ci.py"
)
cc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cc)


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(repo, path, text, msg):
    f = repo / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    _git(repo, "add", path)
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _commit(r, "tools/guard.py", "v1\n", "base")
    _commit(r, "app.py", "a\n", "app")
    return r


def _inspect(repo, base, head, capsys):
    _git(repo, "checkout", "-q", head)
    assert cc.inspect(repo, base, head) == 0
    return json.loads(capsys.readouterr().out)["maintenance_changed"]


def test_a_pr_behind_a_tools_change_does_not_read_as_changing_tools(repo, capsys):
    fork = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "-b", "pr")
    head = _commit(repo, "app.py", "b\n", "pr: app only")
    _git(repo, "checkout", "-q", "main")
    base = _commit(repo, "tools/guard.py", "v2\n", "main moves tools/")
    assert fork != base
    assert _inspect(repo, base, head, capsys) == "false"


def test_a_pr_that_changes_tools_still_reads_as_maintenance(repo, capsys):
    _git(repo, "checkout", "-q", "-b", "pr")
    head = _commit(repo, "tools/guard.py", "mine\n", "pr: tools")
    _git(repo, "checkout", "-q", "main")
    base = _commit(repo, "app.py", "c\n", "main moves app")
    assert _inspect(repo, base, head, capsys) == "true"


def test_a_tools_change_made_before_merging_main_is_still_seen(repo, capsys):
    _git(repo, "checkout", "-q", "-b", "pr")
    _commit(repo, "ci/siblings.txt", "x\n", "pr: ci")
    _git(repo, "checkout", "-q", "main")
    base = _commit(repo, "app.py", "d\n", "main moves app")
    _git(repo, "checkout", "-q", "pr")
    _git(repo, "merge", "-q", "--no-edit", "main")
    head = _git(repo, "rev-parse", "HEAD")
    assert _inspect(repo, base, head, capsys) == "true"


def test_no_common_ancestor_diffs_against_the_base_itself(repo, capsys):
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "--orphan", "lone")
    _git(repo, "rm", "-q", "-rf", ".")
    head = _commit(repo, "app.py", "z\n", "unrelated root")
    # Against main the orphan drops tools/guard.py, so it reads as maintenance.
    assert _inspect(repo, base, head, capsys) == "true"
