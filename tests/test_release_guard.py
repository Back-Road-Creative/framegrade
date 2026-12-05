"""``gomoveshift.release_guard``: no render or post on an install older than the newest
release once that release has been out past the grace (2026-12-05: the workspaces pin
froze at v0.3.221 while v0.3.222..v0.3.226 shipped, and renders ran on old code)."""

from __future__ import annotations

import json
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gomoveshift import release_guard as rg

T0 = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
SITE = Path("/opt/venv/lib/python3.12/site-packages/gomoveshift")
SRC = Path("/home/dev/framegrade/gomoveshift")


def state(latest="0.3.226", since=T0, **more):
    seen = {latest: since, **more}
    return lambda: (latest, seen)


def refuse(kind, installed="0.3.221", now=T0 + rg.GRACE + timedelta(minutes=1), **kw):
    kw.setdefault("state_fn", state())
    return rg.refusal(kind, installed=installed, package_dir=SITE, clock=lambda: now, **kw)


@pytest.mark.parametrize("kind", ["render", "post"])
def test_an_install_behind_the_newest_release_past_the_grace_refuses(kind):
    why = refuse(kind)
    assert why and "0.3.221 is older than release 0.3.226" in why
    assert ("not rendering" if kind == "render" else "not posting") in why


@pytest.mark.parametrize("kind", ["render", "post"])
def test_inside_the_grace_it_runs(kind):
    assert refuse(kind, now=T0 + rg.GRACE - timedelta(minutes=1)) is None


def test_the_clock_runs_from_the_first_release_newer_than_the_install():
    """v0.3.222 known since T0 and v0.3.226 only just seen: still past the grace."""
    now = T0 + rg.GRACE + timedelta(minutes=1)
    fn = state("0.3.226", since=now, **{"0.3.222": T0, "0.3.220": T0 - timedelta(days=3)})
    assert refuse("render", state_fn=fn, now=now)


@pytest.mark.parametrize("installed", ["0.3.226", "0.3.227"])
def test_an_install_at_or_past_the_newest_release_runs(installed):
    assert refuse("render", installed=installed) is None


def test_versions_compare_numerically():
    assert refuse("render", installed="0.3.10", state_fn=state("0.3.9")) is None


def test_unknown_newest_release_fails_closed_for_render_and_open_for_post():
    assert "cannot determine" in refuse("render", state_fn=lambda: None)
    assert refuse("post", state_fn=lambda: None) is None


def test_a_source_checkout_is_not_judged():
    assert rg.refusal("render", installed="0.0.1", package_dir=SRC, state_fn=state()) is None


@pytest.mark.parametrize(
    "args,kind",
    [
        (Namespace(command="drive"), "render"),
        (Namespace(command="day-reels", apply=True), "render"),
        (Namespace(command="day-reels", apply=False), None),
        (Namespace(command="journal-day", apply=True), "render"),
        (Namespace(command="dispatch-queue", apply=True), "post"),
        (Namespace(command="dispatch-queue", apply=False), None),
        (Namespace(command="upload"), "post"),
        (Namespace(command="health"), None),
        (Namespace(command="doctor"), None),
    ],
)
def test_command_kind(args, kind):
    assert rg.command_kind(args) == kind


def test_cli_main_refuses_a_render_with_exit_75(monkeypatch, capsys):
    from gomoveshift import cli

    monkeypatch.setattr("sys.argv", ["gomoveshift", "day-reels", "--apply"])
    monkeypatch.setattr(rg, "gate", lambda args: "installed framegrade 0.3.221 is older")
    called = []
    monkeypatch.setitem(cli._COMMAND_MAP, "day-reels", lambda *a: called.append(a) or 0)
    assert cli.main() == rg.EXIT_REFUSED
    assert not called
    assert "REFUSED (stale framegrade install)" in capsys.readouterr().err


# ---- the release list cache ------------------------------------------------------


def test_release_state_fetches_once_per_ttl_and_records_first_sight(tmp_path):
    path, fetched = tmp_path / "c.json", []
    now = [T0]

    def fetch():
        fetched.append(1)
        return ["0.3.221", "0.3.222"] if len(fetched) == 1 else ["0.3.221", "0.3.222", "0.3.226"]

    assert rg.release_state(path, fetch, lambda: now[0]) == (
        "0.3.222",
        {"0.3.221": T0, "0.3.222": T0},
    )
    now[0] = T0 + rg.TTL - timedelta(seconds=1)
    rg.release_state(path, fetch, lambda: now[0])
    assert len(fetched) == 1
    now[0] = T0 + rg.TTL + timedelta(seconds=1)
    latest, seen = rg.release_state(path, fetch, lambda: now[0])
    assert (latest, seen["0.3.222"], seen["0.3.226"]) == ("0.3.226", T0, now[0])
    assert json.loads(path.read_text())["latest"] == "0.3.226"


def test_a_failed_fetch_uses_a_cache_up_to_seven_days_old_then_gives_none(tmp_path):
    path = tmp_path / "c.json"
    rg.release_state(path, lambda: ["0.3.226"], lambda: T0)

    def down():
        raise OSError("Could not resolve host")

    assert rg.release_state(path, down, lambda: T0 + rg.MAX_STALE)[0] == "0.3.226"
    assert rg.release_state(path, down, lambda: T0 + rg.MAX_STALE + timedelta(minutes=1)) is None


def test_an_unreadable_cache_is_refetched(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("not json")
    assert rg.release_state(path, lambda: ["1.0.0"], lambda: T0)[0] == "1.0.0"


# ---- health check: the release_behind incident -----------------------------------


def test_health_check_rule_reads_the_cache_and_raises_one_row(tmp_path):
    path = tmp_path / "c.json"
    rg.release_state(path, lambda: ["0.3.221", "0.3.226"], lambda: T0)
    notes = []
    now = T0 + rg.GRACE + timedelta(minutes=1)
    rows = rg.release_behind_rows("0.3.221", now, now.isoformat(), notes, path)
    assert [r["kind"] for r in rows] == ["release_behind"]
    assert "renders and posts are refused" in rg.message(rows[0])
    assert rg.release_behind_rows("0.3.226", now, now.isoformat(), notes, path) == []
    assert rg.release_behind_rows("0.3.221", now, "x", notes, tmp_path / "none.json") is None
    assert notes


def test_health_check_names_the_incident():
    from gomoveshift.health import check

    row = {
        "kind": "release_behind",
        "installed_version": "0.3.221",
        "latest_version": "0.3.226",
        "known_since": T0.isoformat(),
    }
    assert "0.3.226" in check._line(row)
