"""The resolved Route Story plan is always shown and kept before a render starts."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace

from gomoveshift.pipeline.route_story import film as film_module
from gomoveshift.pipeline.route_story import review_pack as rp


def _plan():
    group = SimpleNamespace(losers=("b.jpg",), reason="same view")
    left = rp.photos_left_out(
        unplaced_media=[{"media_id": "lost.jpg", "anchor_status": "unanchored"}],
        excluded_pretrip=["old.jpg"],
        selection_groups=[group],
        dropped_for_cap=["extra.jpg"],
    )
    preset = SimpleNamespace(name="social", max_photos=12, max_seconds=90.0)
    return rp.resolved_film_plan(
        preset=preset, planned_seconds=61.23, target_seconds=60.0, map_seconds=30.0,
        photo_seconds=2.5, kept_mapped=["a.jpg"], kept_before=[], kept_after=["z.jpg"],
        left_out=left, clips=[{"name": "c.mp4", "seconds": 8.0}], terrain_source="none (flat rasters)",
    )  # fmt: skip


def test_plan_names_photos_in_and_out_with_reasons_clips_terrain_and_caps():
    plan = _plan()
    assert plan["photos_in"]["mapped"] == ["a.jpg"]
    assert plan["photos_in"]["bookends_after"] == ["z.jpg"]
    reasons = {o["name"]: o["reason"] for o in plan["photos_out"]}
    assert set(reasons) == {"lost.jpg", "old.jpg", "b.jpg", "extra.jpg"}
    assert all(reasons.values())
    assert plan["clips"] == [{"name": "c.mp4", "seconds": 8.0}]
    assert plan["terrain_source"] == "none (flat rasters)"
    assert plan["preset"] == {"name": "social", "max_photos": 12, "max_seconds": 90.0}
    assert plan["target_seconds"] == 60.0 and plan["planned_seconds"] == 61.2


def test_echo_prints_the_plan_and_writes_it_beside_the_film(tmp_path, capsys):
    path = tmp_path / "film-plan.json"
    rp.echo_film_plan(_plan(), path)
    assert "route story plan" in capsys.readouterr().out
    assert json.loads(path.read_text())["terrain_source"].startswith("none")


def test_the_review_pack_gets_a_copy(tmp_path):
    rp.write_film_plan(_plan(), tmp_path / "pack" / rp.PLAN_JSON)
    assert (tmp_path / "pack" / "plan.json").is_file()


def test_main_echoes_the_plan_before_any_render_or_preflight_and_without_a_flag():
    source = Path(film_module.__file__).read_text(encoding="utf-8")
    main = next(
        n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "main"
    )
    first_line = {}
    for node in ast.walk(main):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            first_line[node.func.id] = min(node.lineno, first_line.get(node.func.id, node.lineno))
    echo = first_line["echo_film_plan"]
    assert echo < first_line["run_preflight"] < first_line["render_route_story_film"]
    call = next(
        n for n in ast.walk(main)
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "echo_film_plan"
    )  # fmt: skip
    ancestors = [
        n for n in ast.walk(main)
        if isinstance(n, ast.If) and any(c is call for c in ast.walk(n))
    ]  # fmt: skip
    assert not ancestors, "the plan echo must not sit behind a flag"
