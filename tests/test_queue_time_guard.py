"""No route puts a row in the delivery queue without its queue-time check.

``queue_time.check_item`` runs the drain's holds at queue time, in the transaction that
writes the rows, so a hand route refuses an item that would only be held at its slot
(an unapproved day reel above all). That only holds while every write of a new
delivery row goes through it. This scan keeps it that way: a new ``INSERT INTO
deliveries``, a new caller of the row writers, a caller of the plan enqueue that does
not say which route it is, or a second caller of the day-reel queue-time check, fails
here until it is wired through the check (or the scan is changed on purpose).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "gomoveshift"

_INSERT = re.compile(r"\bINSERT\s+(?:OR\s+\w+\s+)?INTO\s+deliveries\b", re.I)

#: The only functions that write a new delivery row, each running ``check_item`` itself
#: or only ever called from one that does (``ROW_WRITER_CALLERS``).
ROW_WRITERS = {
    "gomoveshift/publishing/queue.py:enqueue",
    "gomoveshift/publishing/queue.py:recover_terminal_delivery",
    # Writes the photo post into the rehearsal's copy of the media bridge's spool (its
    # own database, which shares the schema), never the publishing queue.
    "gomoveshift/publishing/rehearsal/fixture.py:simulate_photo_post",
    # A drill's setup: a sibling Short already published, in the rehearsal's COPY of the
    # queue (never the live one: the rehearsal refuses the live data root).
    "gomoveshift/publishing/rehearsal/drills.py:seed_youtube_sibling",
}
#: Who may call each row writer: ``queue.enqueue_row`` is ``enqueue``'s write in the
#: caller's transaction, and its one caller runs ``queue_time.check_item`` in that same
#: transaction. ``queue.enqueue`` (it commits) has no other product caller.
ROW_WRITER_CALLERS = {
    "enqueue_row": {
        "gomoveshift/publishing/enqueue_from_plan.py:_enqueue_records",
    },
    "enqueue": {
        "gomoveshift/publishing/queue.py:enqueue_row",
    },
}
#: Functions that must call ``check_item`` themselves.
CHECKED = {
    "gomoveshift/publishing/queue.py:recover_terminal_delivery",
    "gomoveshift/publishing/enqueue_from_plan.py:_enqueue_records",
}


def _functions(tree):
    """``(name, node)`` of every function, outermost name for nested ones."""
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, node
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    yield f"{node.name}.{item.name}", item


def _called(node) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _strings(node):
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            yield sub.value
        elif isinstance(sub, ast.JoinedStr):
            yield "".join(
                v.value
                for v in sub.values
                if isinstance(v, ast.Constant) and isinstance(v.value, str)
            )


def scan(files: dict) -> dict:
    """``{"writers": {...}, "calls": {callee: {where}}, "checks": {where}, "plan_calls":
    [(where, has_route)], "reel_check_callers": {where}}`` for ``{path: source}``.
    A module-level statement counts as ``<path>:<module>``."""
    out = {"writers": set(), "calls": {}, "checks": set(), "plan_calls": [], "reel_check": set()}
    for path, source in files.items():
        tree = ast.parse(source)
        scopes = list(_functions(tree))
        covered = {id(n) for _, fn in scopes for n in ast.walk(fn)}
        module = [n for n in tree.body if id(n) not in covered]
        scopes.append(("<module>", ast.Module(body=module, type_ignores=[])))
        for name, fn in scopes:
            where = f"{path}:{name}"
            if any(_INSERT.search(text) for text in _strings(fn)):
                out["writers"].add(where)
            for node in ast.walk(fn):
                if not isinstance(node, ast.Call):
                    continue
                callee = _called(node)
                if callee in ROW_WRITER_CALLERS:
                    out["calls"].setdefault(callee, set()).add(where)
                if callee == "check_item":
                    out["checks"].add(where)
                if callee == "queue_time_problem":
                    out["reel_check"].add(where)
                if callee == "enqueue_from_plan_sidecar":
                    has_route = any(k.arg == "route" for k in node.keywords)
                    out["plan_calls"].append((where, has_route))
    return out


def _package_sources() -> dict:
    return {
        str(path.relative_to(ROOT)): path.read_text(encoding="utf-8")
        for path in sorted(PACKAGE.rglob("*.py"))
    }


def _problems(found: dict) -> list:
    problems = []
    for where in sorted(found["writers"] - ROW_WRITERS):
        problems.append(f"{where} writes a delivery row outside the checked writers")
    for callee, allowed in ROW_WRITER_CALLERS.items():
        for where in sorted(found["calls"].get(callee, set()) - allowed):
            if where.endswith(f":{callee}"):
                continue  # the definition's own recursion guard, never a caller
            problems.append(f"{where} calls {callee}() around queue_time.check_item")
    for where in sorted(CHECKED - found["checks"]):
        problems.append(f"{where} no longer runs queue_time.check_item")
    for where, has_route in found["plan_calls"]:
        if not has_route:
            problems.append(f"{where} queues a plan without saying its route (hand/pipeline)")
    for where in sorted(found["reel_check"]):
        if not where.endswith("publishing/queue_time.py:item_problems"):
            problems.append(f"{where} runs the day-reel queue-time check around check_item")
    return problems


def test_every_route_that_queues_a_delivery_runs_the_queue_time_check():
    assert _problems(scan(_package_sources())) == []


def test_the_known_routes_are_all_found():
    """The scan sees what it guards: a scan that finds nothing proves nothing."""
    found = scan(_package_sources())
    assert found["writers"] == ROW_WRITERS
    assert CHECKED <= found["checks"]
    callers = {where.rsplit(":", 1)[0] for where, _ in found["plan_calls"]}
    assert {
        "gomoveshift/publishing/day_reels.py",
        "gomoveshift/cli/handlers/enqueue_plan.py",
        "gomoveshift/cli/handlers/enqueue_asset.py",
        "gomoveshift/cli/handlers/queue_time.py",
    } <= callers


def test_the_guard_catches_a_new_route_around_the_check():
    """A new enqueue path in any of the three shapes is caught."""
    files = _package_sources()
    files["gomoveshift/publishing/new_route.py"] = """
from .queue import enqueue, enqueue_row
from .enqueue_from_plan import enqueue_from_plan_sidecar


def raw(conn):
    conn.execute("INSERT INTO deliveries (project_name) VALUES ('day-reel-x')")


def wrapped(conn):
    enqueue(conn, "day-reel-x", 0, "youtube", "h")
    enqueue_row(conn, "day-reel-x", 0, "facebook", "h")


def one_off(conn, path):
    enqueue_from_plan_sidecar(conn, path)
"""
    problems = "\n".join(_problems(scan(files)))
    assert "new_route.py:raw writes a delivery row" in problems
    assert "new_route.py:wrapped calls enqueue()" in problems
    assert "new_route.py:wrapped calls enqueue_row()" in problems
    assert "new_route.py:one_off queues a plan without saying its route" in problems
