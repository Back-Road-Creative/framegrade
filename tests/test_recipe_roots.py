"""A drive re-run staged off the health stages root (``GMS_INTERMEDIATE_DIR`` inside WSL when C:
is short) is still the run the backlog publishes, heals and holds (framegrade issue 697).

Galley Head's fresh render staged under the cache home; the hourly publish retry read the old
``/mnt/c`` copy and refused it as stale."""

from __future__ import annotations

import os
import re
from pathlib import Path

from gomoveshift.health import publish, resume

PROJECT = "ireland-2025-09-20-galley-head-ardfield"
ROOT = Path(__file__).resolve().parent.parent


def _recipe(stage: Path, mtime: float) -> Path:
    stage.mkdir(parents=True)
    path = stage / "resume.json"
    path.write_text('{"schema": "resume-recipe/1", "argv": ["drive"]}\n')
    os.utime(path, (mtime, mtime))
    return path


def test_the_newer_run_staged_in_the_cache_home_wins_over_the_stages_root_copy(
    tmp_path, monkeypatch
):
    cache = tmp_path / "cache"
    monkeypatch.setenv("GMS_CACHE_HOME", str(cache))
    monkeypatch.delenv("GMS_INTERMEDIATE_DIR", raising=False)
    stages = tmp_path / "mnt-c-stages"
    _recipe(stages / PROJECT / PROJECT / "_stages", 1_000)
    fresh = _recipe(resume.recipe_roots(stages)[1] / PROJECT / PROJECT / "_stages", 2_000)
    assert publish.find_recipe(stages, PROJECT) == fresh


def test_a_run_staged_only_off_the_stages_root_is_found(tmp_path):
    stages, wsl = tmp_path / "stages", tmp_path / "wsl-cache"
    only = _recipe(wsl / PROJECT / PROJECT / "_stages", 1_000)
    assert resume.drive_recipes(stages, PROJECT, extra_roots=[wsl]) == [only]


def test_the_stages_root_alone_still_works(tmp_path):
    stages = tmp_path / "stages"
    one = _recipe(stages / PROJECT / "_stages", 1_000)
    assert resume.drive_recipes(stages, PROJECT, extra_roots=[]) == [one]


def test_a_superseded_run_is_never_a_live_recipe(tmp_path):
    stages, wsl = tmp_path / "stages", tmp_path / "wsl"
    _recipe(wsl / PROJECT / "_superseded" / PROJECT / "_stages", 3_000)
    live = _recipe(stages / PROJECT / PROJECT / "_stages", 1_000)
    assert resume.drive_recipes(stages, PROJECT, extra_roots=[wsl]) == [live]


def test_a_root_named_twice_is_searched_once(tmp_path):
    stages = tmp_path / "stages"
    one = _recipe(stages / PROJECT / "_stages", 1_000)
    assert resume.drive_recipes(stages, PROJECT, extra_roots=[stages, stages]) == [one]


def test_no_health_module_globs_for_a_recipe_under_one_root_only():
    # Every recipe lookup goes through resume.drive_recipes so a run staged elsewhere is never
    # invisible to one path and visible to another. launch._supersede reads the dirs it moves.
    pattern = re.compile(r"\.glob\([^)]*_stages/resume\.json")
    offenders = []
    for path in sorted((ROOT / "gomoveshift" / "health").glob("*.py")):
        if path.name == "resume.py":
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            moved_dirs = path.name == "launch.py" and "for root in roots" in line
            if pattern.search(line) and not moved_dirs:
                offenders.append(f"{path.name}:{n}: {line.strip()}")
    assert offenders == []
