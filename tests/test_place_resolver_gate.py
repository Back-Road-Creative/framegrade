"""The place resolver gate: a place label reaches a render or the queue only through
``gomoveshift.places``.

* No module may call a reverse geocoder directly, except the ones listed here with the
  number of direct calls they had when the resolver landed. The count may only go down:
  a new caller, or a new call in a listed module, fails here and must use
  ``gomoveshift.places`` (``resolve_place`` / ``place_label`` / ``route_label`` /
  ``nearby_features`` / ``bracket_geocode_fn``).
* Every bracket-route caller hands it the resolver's ``bracket_geocode_fn``, never the
  live client's ``reverse_geocode_detailed`` (the Kerry fix-up job).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import gomoveshift

ROOT = Path(gomoveshift.__file__).parent
DIRECT = re.compile(r"reverse_geocode_detailed\(|\.reverse_geocode\(|NominatimRoadsClient\(")

#: Direct reverse-geocoder calls per module when the resolver landed (2026-12-06). Lower a
#: count when a call moves onto ``gomoveshift.places``; never raise one or add a module.
GRANDFATHERED = {
    "catalog/classify.py": 1,
    "pipeline/chapters/generator.py": 1,
    "pipeline/chapters/nominatim_source.py": 5,  # the live client adapter itself
    "pipeline/gps_enrichment.py": 3,
    "pipeline/ingest/geocoding.py": 2,  # builds the shared live client
    "pipeline/ingest/ost_formatter.py": 4,
    "pipeline/inserts.py": 2,
    "pipeline/location_evidence.py": 1,
    "pipeline/place_shape.py": 1,
    "pipeline/route_claims.py": 1,
    "pipeline/route_profile.py": 1,
    "pipeline/stop_mask.py": 1,
    "pipeline/title_builder.py": 3,
    "places/resolver.py": 4,  # the resolver: its live source, and the bracket fallback
    "publishing/day_reels.py": 1,
}


def _direct_calls() -> dict:
    found = {}
    for path in sorted(ROOT.rglob("*.py")):
        count = len(DIRECT.findall(path.read_text(encoding="utf-8")))
        if count:
            found[path.relative_to(ROOT).as_posix()] = count
    return found


def test_no_new_direct_reverse_geocoder_call():
    found = _direct_calls()
    new = sorted(set(found) - set(GRANDFATHERED))
    assert not new, (
        f"{new} call a reverse geocoder directly; name places through gomoveshift.places "
        "(resolve_place, place_label, route_label, nearby_features, bracket_geocode_fn)"
    )
    grown = {m: (GRANDFATHERED[m], n) for m, n in found.items() if n > GRANDFATHERED.get(m, 0)}
    assert not grown, f"more direct reverse-geocoder calls than allowed (allowed, found): {grown}"


def test_the_grandfathered_list_has_no_stale_entries():
    found = _direct_calls()
    stale = {m: (n, found.get(m, 0)) for m, n in GRANDFATHERED.items() if found.get(m, 0) < n}
    assert not stale, f"lower these counts to what the code now has (listed, found): {stale}"


def _bracket_calls():
    for path in sorted(ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                if name == "resolve_bracket_route":
                    yield path.relative_to(ROOT).as_posix(), node


def test_bracket_fixes_are_geocoded_through_the_resolver():
    calls = list(_bracket_calls())
    assert calls, "the bracket route is called somewhere"
    for module, node in calls:
        kw = {k.arg: k.value for k in node.keywords}
        geo = kw.get("geocode_fn")
        assert geo is not None, f"{module}:{node.lineno} passes no geocode_fn"
        src = ast.unparse(geo)
        assert "reverse_geocode_detailed" not in src, (
            f"{module}:{node.lineno} hands the bracket route the live geocoder ({src}); "
            "use gomoveshift.places.bracket_geocode_fn"
        )
    sources = (ROOT / "pipeline/gps_enrichment.py").read_text() + (
        ROOT / "cli/handlers/queue_recover.py"
    ).read_text()
    assert sources.count("bracket_geocode_fn(") >= 2
