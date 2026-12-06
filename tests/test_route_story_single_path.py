"""One trail-video pathway: only the named callers may reach the Route Story renderer.

``journal-day --route-reel`` (``journal_day/route_reel.py``), the drive's trail film
(``pipeline/drive_phases/trail_film.py``) and the ``route-story-film`` CLI handler are
the callers. A new caller, or a second map/trail renderer, needs JP's approval,
recorded by adding it to the allow-list below with a comment saying who approved it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import gomoveshift

PKG = Path(gomoveshift.__file__).parent
FILM = "gomoveshift.pipeline.route_story.film"

#: Modules outside ``pipeline/route_story/`` that may import ``route_story.film``.
FILM_CALLERS = {
    "journal_day/route_reel.py",  # the journal-day route reel (named by the plan)
    "pipeline/drive_phases/trail_film.py",  # the drive's trail film (named by the plan)
    "cli/handlers/route_story_film.py",  # the route-story-film CLI handler (named by the plan)
    # NOT one of the three named callers; found importing film today. It takes only the
    # privacy-zone argparse type (``_privacy_zone_arg``), not a render entry point, so
    # journal-day's own flag parses zones exactly like the film's.
    "cli/parser.py",
    # Also not one of the three; the same ``_privacy_zone_arg`` type only (zone parsing
    # for route claims), no render entry point.
    "pipeline/route_claims.py",
}

#: Needle -> modules outside route_story/ and journal_day/ allowed to contain it.
OTHER_RENDERERS: dict[str, set[str]] = {
    "tile.openstreetmap.org": set(),  # no map-tile fetching outside route_story/
    "find_walks(": set(),  # no second trail finder
}


def _sources():
    return [
        (p.relative_to(PKG).as_posix(), p.read_text(encoding="utf-8"))
        for p in sorted(PKG.rglob("*.py"))
    ]


def _imports_film(rel: str, tree: ast.AST) -> bool:
    package = ["gomoveshift", *rel.split("/")[:-1]]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name == FILM for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package[: len(package) - (node.level - 1)]
                module = ".".join([*parts, *([node.module] if node.module else [])])
            else:
                module = node.module or ""
            if module == FILM:
                return True
            if module == FILM.rsplit(".", 1)[0] and any(a.name == "film" for a in node.names):
                return True
    return False


def test_only_the_named_callers_import_the_film_renderer():
    found = {
        rel
        for rel, text in _sources()
        if not rel.startswith("pipeline/route_story/") and _imports_film(rel, ast.parse(text))
    }
    new = sorted(found - FILM_CALLERS)
    assert not new, f"new route_story.film caller(s) need JP's approval: {new}"
    assert {"journal_day/route_reel.py", "pipeline/drive_phases/trail_film.py"} <= found


def test_no_second_map_or_trail_renderer_appears():
    hits = [
        f"{rel}: {needle}"
        for rel, text in _sources()
        if not rel.startswith(("pipeline/route_story/", "journal_day/"))
        for needle, allowed in OTHER_RENDERERS.items()
        if needle in text and rel not in allowed
    ]
    assert not hits, f"a second trail/map renderer needs JP's approval: {hits}"
