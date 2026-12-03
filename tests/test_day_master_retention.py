"""No pipeline code deletes a finished day master.

The master is the only economical source for re-cut Shorts (a count change, a place-label
fix) until every output from it is published. Galley Head's 74 GB master was dropped right
after its day completed (2026-12-02), and the 14-Short re-run then needed a multi-hour
re-encode. A stage root, master included, is released only after the upload receipt and the
social queue prove everything published (the operator's receipt-gated stage release).
"""

import ast
from pathlib import Path

import gomoveshift

_DELETERS = {"unlink", "remove", "rmtree", "unlink_missing"}


def _deletes_of_masters():
    root = Path(gomoveshift.__file__).parent
    hits = []
    for path in sorted(root.rglob("*.py")):
        src = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(src)):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name not in _DELETERS:
                continue
            target = ast.get_source_segment(src, func.value if name == "unlink" else node) or ""
            # The encoder's own ``tmp_master_path`` scratch file is not a finished master.
            if "master" in target.lower() and "tmp_master" not in target:
                hits.append(f"{path.relative_to(root.parent)}:{node.lineno}: {target}")
    return hits


def test_no_code_path_deletes_a_day_master():
    assert _deletes_of_masters() == []


def test_the_scan_sees_a_master_delete(tmp_path, monkeypatch):
    pkg = tmp_path / "gomoveshift"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "x.py").write_text("def f(day_dir):\n    (day_dir / 'day_master.mp4').unlink()\n")
    monkeypatch.setattr(gomoveshift, "__file__", str(pkg / "__init__.py"))
    assert len(_deletes_of_masters()) == 1
