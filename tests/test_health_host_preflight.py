"""A missing host setting alarms instead of silently stopping posts (2026-12-04).

Before: a ``brand.yaml`` with no ``seo: cadence: timezone:`` made slot seeding refuse, and a host
without the colour emoji font (or Pillow without raqm) held every day reel with a flag, and
``health check`` said nothing about either: posts just stopped. Now rule 21
(``brand_time_zone_missing``) and rule 22 (``reel_flag_cannot_render``) raise an incident and push
it the first tick they are seen, naming the file or what is missing, and close once it is fixed.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from gomoveshift.health import check as check_mod
from gomoveshift.health import run_check

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
#: The real probe, kept before the autouse conftest fixture swaps in "this host can draw a flag".
_REAL_FLAG_PROBLEM = check_mod.flag_problem
SHIPPED_BRAND = (
    Path(__file__).resolve().parents[1] / "gomoveshift" / "console" / "brands" / "gomoveshift"
)


def _run(tmp_path, sent):
    return run_check(
        SimpleNamespace(seo=SimpleNamespace(storage_path="relative/seo")),
        incidents_dir=tmp_path / "inc", jobs_dir=tmp_path / "jobs", code_root=tmp_path,
        staging_sha="abc", now=NOW, notify_fn=lambda e, p, t: sent.append((e, t)) or True,
    )  # fmt: skip


def _host_brand(tmp_path: Path, zone_line: str) -> Path:
    host = tmp_path / "brands"
    (host / "gomoveshift").mkdir(parents=True)
    text = (SHIPPED_BRAND / "brand.yaml").read_text(encoding="utf-8")
    text = re.sub(r"(?m)^(\s*)timezone:.*$", lambda m: zone_line.format(m[1]), text)
    (host / "gomoveshift" / "brand.yaml").write_text(text, encoding="utf-8")
    return host / "gomoveshift" / "brand.yaml"


def test_a_brand_naming_no_time_zone_is_an_incident_pushed_at_once(tmp_path, monkeypatch):
    brand = _host_brand(tmp_path, "{}# timezone removed")
    monkeypatch.setenv("GMS_BRANDS_DIR", str(brand.parent.parent))
    sent = []
    out = _run(tmp_path, sent)
    (row,) = [r for r in out["incidents"] if r["kind"] == "brand_time_zone_missing"]
    assert row["brand_yaml"] == str(brand) and "never guessed" in row["why"]
    events = [e for e, _ in sent]
    assert events.count("health_brand_time_zone_missing") == 1
    text = next(t for e, t in sent if e == "health_brand_time_zone_missing")
    assert str(brand) in text and "no slot is planned" in text
    # the next tick does not push it again
    sent.clear()
    _run(tmp_path, sent)
    assert "health_brand_time_zone_missing" not in [e for e, _ in sent]
    # the zone is configured: the incident closes
    _host_brand(tmp_path / "fixed", "{}timezone: Asia/Tokyo")
    monkeypatch.setenv("GMS_BRANDS_DIR", str(tmp_path / "fixed" / "brands"))
    out = _run(tmp_path, [])
    assert "brand_time_zone_missing" in out["resolved"]


def test_an_unknown_zone_name_is_the_same_incident(tmp_path, monkeypatch):
    brand = _host_brand(tmp_path, "{}timezone: Not/AZone")
    monkeypatch.setenv("GMS_BRANDS_DIR", str(brand.parent.parent))
    out = _run(tmp_path, [])
    (row,) = [r for r in out["incidents"] if r["kind"] == "brand_time_zone_missing"]
    assert "not a known zone" in row["why"]


def test_the_shipped_brand_raises_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv("GMS_BRANDS_DIR", raising=False)
    out = _run(tmp_path, [])
    assert not [r for r in out["incidents"] if r["kind"] == "brand_time_zone_missing"]


def _reels_venv(code_root: Path, answer: str) -> Path:
    """A code root whose ``.venv`` interpreter answers the flag probe with ``answer``."""
    bin_dir = code_root / ".venvs" / "abc123" / "bin"
    bin_dir.mkdir(parents=True)
    python = bin_dir / "python"
    python.write_text(f"#!/bin/sh\nprintf '%s\\n' '{answer}'\n", encoding="utf-8")
    python.chmod(0o755)
    (code_root / ".venv").symlink_to(code_root / ".venvs" / "abc123")
    return python


def test_a_host_that_cannot_draw_a_flag_is_an_incident_naming_what_is_missing(
    tmp_path, monkeypatch
):
    """The real probe, run in a real reels venv (this runner's, under the code root's .venv)."""
    import sys

    from gomoveshift.publishing import day_reels

    monkeypatch.setattr(check_mod, "flag_problem", _REAL_FLAG_PROBLEM)
    monkeypatch.setenv(day_reels.EMOJI_FONT_ENV, str(tmp_path / "no-such-font.ttf"))
    root = tmp_path / "code"
    root.mkdir()
    (root / ".venv").symlink_to(Path(sys.prefix))
    sent = []
    out = run_check(
        SimpleNamespace(seo=SimpleNamespace(storage_path="relative/seo")),
        incidents_dir=tmp_path / "inc", jobs_dir=tmp_path / "jobs", code_root=root,
        staging_sha="abc", now=NOW, notify_fn=lambda e, p, t: sent.append((e, t)) or True,
    )  # fmt: skip
    (row,) = [r for r in out["incidents"] if r["kind"] == "reel_flag_cannot_render"]
    assert "no colour emoji font" in row["why"] and "no-such-font.ttf" in row["why"]
    assert row["python"] == str(Path(sys.prefix).resolve() / "bin" / "python")
    assert row["python_from"] == ".venv"
    assert [e for e, _ in sent].count("health_reel_flag_cannot_render") == 1
    text = next(t for e, t in sent if e == "health_reel_flag_cannot_render")
    assert "fonts-noto-color-emoji" in text and "held" in text and row["python"] in text
    # fixed: the incident closes
    monkeypatch.setattr(check_mod, "flag_problem", lambda python, code_root: None)
    assert "reel_flag_cannot_render" in _run(tmp_path, [])["resolved"]


# 2026-12-04 follow-up: rule 22 probed the interpreter running ``health check``, which need not
# be the one that draws reels. It now runs the probe in the code root's ``.venv`` (what the
# dispatch cron's ``day-reels`` runs) and records which interpreter it checked.
def test_rule_22_checks_the_reels_venv_not_the_checks_own_interpreter(tmp_path, monkeypatch):
    monkeypatch.setattr(check_mod, "flag_problem", _REAL_FLAG_PROBLEM)
    root = tmp_path / "code"
    root.mkdir()
    python = _reels_venv(root, '{"why": "reels venv: no colour emoji font"}')
    sent = []
    out = run_check(
        SimpleNamespace(seo=SimpleNamespace(storage_path="relative/seo")),
        incidents_dir=tmp_path / "inc", jobs_dir=tmp_path / "jobs", code_root=root,
        staging_sha="abc", now=NOW, notify_fn=lambda e, p, t: sent.append((e, t)) or True,
    )  # fmt: skip
    (row,) = [r for r in out["incidents"] if r["kind"] == "reel_flag_cannot_render"]
    assert row["why"] == "reels venv: no colour emoji font"
    assert row["python"] == str(python.resolve()) and row["python_from"] == ".venv"
    text = next(t for e, t in sent if e == "health_reel_flag_cannot_render")
    assert str(python.resolve()) in text


def test_a_reels_venv_that_can_draw_raises_nothing(tmp_path, monkeypatch):
    from gomoveshift.publishing import day_reels

    monkeypatch.setattr(check_mod, "flag_problem", _REAL_FLAG_PROBLEM)
    # The check's own interpreter cannot draw (no font), the reels venv can: no incident.
    monkeypatch.setenv(day_reels.EMOJI_FONT_ENV, str(tmp_path / "no-such-font.ttf"))
    root = tmp_path / "code"
    root.mkdir()
    _reels_venv(root, '{"why": null}')
    out = run_check(
        SimpleNamespace(seo=SimpleNamespace(storage_path="relative/seo")),
        incidents_dir=tmp_path / "inc", jobs_dir=tmp_path / "jobs", code_root=root,
        staging_sha="abc", now=NOW, notify_fn=lambda e, p, t: True,
    )  # fmt: skip
    assert not [r for r in out["incidents"] if r["kind"] == "reel_flag_cannot_render"]


@pytest.mark.parametrize(
    "answer, expect",
    [("not json", "answered nothing readable"), ('{"other": 1}', "answered nothing readable")],
)
def test_an_unreadable_probe_answer_is_the_incident(tmp_path, answer, expect):
    root = tmp_path / "code"
    root.mkdir()
    python = _reels_venv(root, answer)
    why = _REAL_FLAG_PROBLEM(str(python), root)
    assert expect in why and str(python) in why


def test_a_probe_that_fails_or_cannot_start_is_the_incident(tmp_path):
    failing = tmp_path / "python"
    failing.write_text("#!/bin/sh\necho 'ModuleNotFoundError: No module named PIL' >&2\nexit 1\n")
    failing.chmod(0o755)
    why = _REAL_FLAG_PROBLEM(str(failing), tmp_path)
    assert "exit 1" in why and "No module named PIL" in why
    why = _REAL_FLAG_PROBLEM(str(tmp_path / "missing" / "python"), tmp_path)
    assert "could not run" in why


def test_without_a_venv_the_row_says_it_checked_its_own_interpreter(tmp_path):
    import sys

    python, python_from = check_mod.reels_python(tmp_path)
    assert python == sys.executable and "own interpreter" in python_from


def test_published_venvs_current_is_the_fallback(tmp_path):
    (tmp_path / ".venvs" / "v1" / "bin").mkdir(parents=True)
    (tmp_path / ".venvs" / "v1" / "bin" / "python").write_text("")
    (tmp_path / ".venvs" / "current").symlink_to(tmp_path / ".venvs" / "v1")
    python, python_from = check_mod.reels_python(tmp_path)
    assert python == str((tmp_path / ".venvs" / "v1").resolve() / "bin" / "python")
    assert python_from == ".venvs/current"


def test_the_probe_names_every_missing_piece(tmp_path, monkeypatch):
    from PIL import features

    from gomoveshift.publishing import day_reels

    monkeypatch.setenv(day_reels.EMOJI_FONT_ENV, str(tmp_path / "gone.ttf"))
    monkeypatch.setattr(features, "check", lambda name: False if name == "raqm" else True)
    why = day_reels.flag_render_problem()
    assert "raqm" in why and "no colour emoji font" in why


@pytest.mark.skipif(
    not any(os.path.isfile(p) for p in
            ("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",)),
    reason="no colour emoji font on this runner",
)  # fmt: skip
def test_a_host_with_the_font_and_raqm_draws_a_flag(monkeypatch):
    from PIL import features

    from gomoveshift.publishing import day_reels

    if not features.check("raqm"):
        pytest.skip("Pillow without raqm on this runner")
    monkeypatch.delenv(day_reels.EMOJI_FONT_ENV, raising=False)
    assert day_reels.flag_render_problem() is None
