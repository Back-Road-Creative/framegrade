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


MAIN = "a" * 40  # framegrade main's head in these tests
OLD = "b" * 40  # an older commit on main


def refuse(kind, installed="0.3.221", now=T0 + rg.GRACE + timedelta(minutes=1), **kw):
    """Rule one's cases: the install is at main's head unless a test says otherwise."""
    kw.setdefault("state_fn", state())
    kw.setdefault("head_fn", lambda: (MAIN, {}))
    kw.setdefault("commit_fn", lambda: MAIN)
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


# ---- rule two: renders only at framegrade main's head ---------------------------


def test_merges_after_the_newest_release_refuse_a_render_at_once_but_not_a_post():
    """2026-12-06: #887 and #888 merged after v0.3.238; the install was v0.3.238, the
    newest release, and renders ran on it. No grace: merged code takes effect first."""
    kw = dict(
        state_fn=state("0.3.238", since=T0),
        head_fn=lambda: (MAIN, {"0.3.238": OLD}),
        commit_fn=lambda: OLD,
        now=T0 + timedelta(minutes=1),
    )
    why = refuse("render", installed="0.3.238", **kw)
    assert why and "main (aaaaaaaaaaaa) has merges" in why and "0.3.238 (bbbbbbbbbbbb)" in why
    assert "not rendering on old code" in why
    assert refuse("post", installed="0.3.238", **kw) is None


def test_a_render_at_mains_head_runs():
    assert (
        refuse("render", installed="0.3.238", state_fn=state("0.3.238"), commit_fn=lambda: MAIN)
        is None
    )


def test_without_pips_record_the_installed_versions_own_tag_names_the_commit():
    kw = dict(state_fn=state("0.3.238"), commit_fn=lambda: None)
    assert (
        refuse("render", installed="0.3.238", head_fn=lambda: (MAIN, {"0.3.238": MAIN}), **kw)
        is None
    )
    assert "has merges" in refuse(
        "render", installed="0.3.238", head_fn=lambda: (MAIN, {"0.3.238": OLD}), **kw
    )
    why = refuse("render", installed="0.3.238", head_fn=lambda: (MAIN, {}), **kw)
    assert "cannot tell which commit" in why


@pytest.mark.parametrize("head", [None, (None, {}), (None, {"0.3.238": MAIN})])
def test_an_unknown_main_head_fails_closed_for_render(head):
    why = refuse("render", installed="0.3.238", state_fn=state("0.3.238"), head_fn=lambda: head)
    assert "cannot determine framegrade main's head" in why
    assert (
        refuse("post", installed="0.3.238", state_fn=state("0.3.238"), head_fn=lambda: head) is None
    )


def test_a_source_checkout_is_not_judged_by_rule_two_either():
    assert (
        rg.refusal(
            "render",
            installed="0.3.238",
            package_dir=SRC,
            state_fn=state("0.3.238"),
            head_fn=lambda: (MAIN, {}),
            commit_fn=lambda: OLD,
        )  # fmt: skip
        is None
    )


LS_REMOTE = f"""{MAIN}\trefs/heads/main
{"c" * 40}\trefs/tags/v0.3.237
{"d" * 40}\trefs/tags/v0.3.237^{{}}
{"e" * 40}\trefs/tags/v0.3.238
{OLD}\trefs/tags/v0.3.238^{{}}
{"f" * 40}\trefs/tags/v0.3.9
{"0" * 40}\trefs/tags/vnext
"""


def test_one_ls_remote_gives_the_tags_peeled_and_mains_head():
    got = rg.parse_ls_remote(LS_REMOTE)
    assert got["main"] == MAIN
    assert got["versions"] == ["0.3.9", "0.3.237", "0.3.238"]
    assert got["tags"] == {"0.3.237": "d" * 40, "0.3.238": OLD, "0.3.9": "f" * 40}
    with pytest.raises(OSError, match="refs/heads/main"):
        rg.parse_ls_remote(LS_REMOTE.split("\n", 1)[1])
    with pytest.raises(OSError, match="release tags"):
        rg.parse_ls_remote(f"{MAIN}\trefs/heads/main\n")


def test_fetch_remote_asks_for_main_and_the_tags_in_one_call(monkeypatch):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return type("Done", (), {"returncode": 0, "stdout": LS_REMOTE, "stderr": ""})()

    monkeypatch.setattr(rg.subprocess, "run", run)
    assert rg.fetch_remote()["main"] == MAIN
    assert rg.fetch_releases() == ["0.3.9", "0.3.237", "0.3.238"]
    assert calls[0][-2:] == ["refs/heads/main", "refs/tags/v*"] and len(calls) == 2


def test_mains_head_is_cached_with_the_tags_and_read_without_a_second_fetch(tmp_path):
    path, fetched = tmp_path / "c.json", []

    def fetch():
        fetched.append(1)
        return rg.parse_ls_remote(LS_REMOTE)

    assert rg.release_state(path, fetch, lambda: T0)[0] == "0.3.238"
    assert rg.head_state(path, fetch=fetch, clock=lambda: T0 + timedelta(minutes=1)) == (
        MAIN,
        {"0.3.237": "d" * 40, "0.3.238": OLD, "0.3.9": "f" * 40},
    )
    assert len(fetched) == 1

    def down():
        raise OSError("Could not resolve host")

    assert rg.head_state(path, fetch=down, clock=lambda: T0 + rg.MAX_STALE)[0] == MAIN
    assert (
        rg.head_state(path, fetch=down, clock=lambda: T0 + rg.MAX_STALE + timedelta(minutes=1))
        is None
    )


def test_a_cache_from_before_rule_two_leaves_mains_head_unknown(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"latest": "0.3.238", "fetched_at": T0.isoformat()}))
    assert rg.head_state(path, fetch=lambda: 1 / 0, clock=lambda: T0) == (None, {})


# ---- one alert per stuck install --------------------------------------------------


def test_alert_once_sends_each_key_once_and_retries_an_undelivered_one(tmp_path):
    path, sent = tmp_path / "alerted.json", []
    results = iter([False, True, True])

    def send(text):
        sent.append(text)
        return next(results)

    assert rg.alert_once("behind", "render:0.3.238", path, send) is False  # not delivered
    assert rg.alert_once("behind", "render:0.3.238", path, send) is True
    assert rg.alert_once("behind again", "render:0.3.238", path, send) is False
    assert len(sent) == 2
    assert rg.alert_once("next install", "render:0.3.239", path, send) is True
    assert rg.alert_once("x", "k", path, lambda text: 1 / 0) is False  # never raises


def test_require_and_main_gate_alert_on_a_refusal(monkeypatch, capsys):
    alerts = []
    monkeypatch.setattr(rg, "alert_once", lambda why, key, *a, **k: alerts.append((why, key)))
    monkeypatch.setattr(rg, "refusal", lambda kind, **kw: "main has merges")
    assert rg.require("render", installed="0.3.238") == "main has merges"
    assert alerts == [("Not rendering: main has merges", "render:0.3.238")]
    monkeypatch.setattr(rg, "refusal", lambda kind, **kw: None)
    assert rg.require("render") is None and len(alerts) == 1
    monkeypatch.setattr(rg, "gate", lambda args: "main has merges")
    assert rg.main_gate(Namespace(command="drive")) == rg.EXIT_REFUSED
    assert len(alerts) == 2 and alerts[1][1].startswith("render:")
    assert "REFUSED (stale framegrade install)" in capsys.readouterr().err


def test_exit_if_refused_exits_75(monkeypatch, capsys):
    monkeypatch.setattr(rg, "require", lambda kind: "main has merges")
    with pytest.raises(SystemExit) as done:
        rg.exit_if_refused("render")
    assert done.value.code == rg.EXIT_REFUSED == 75
    monkeypatch.setattr(rg, "require", lambda kind: None)
    rg.exit_if_refused("render")


# ---- every render path is gated --------------------------------------------------

#: One valid command line per render path: long forms, photo reels and stills, day
#: reels, journal days, Route Story films.
RENDER_ARGV = {
    "drive": ["drive", "/in"],
    "pipeline": ["pipeline", "/in.mp4", "--publish", "mon"],
    "process": ["process", "/in.mp4", "/analysis.json"],
    "batch": ["batch", "/in"],
    "day-reels": ["day-reels", "--apply"],
    "day-reels run": ["day-reels", "run", "--apply"],
    "journal-day": ["journal-day", "/in", "--notes", "/n", "--trip", "t", "--day", "1", "--apply"],
    "journal-day reel": [
        "journal-day", "/in", "--notes", "/n", "--trip", "t", "--day", "1",
        "--reel-only", "--reel-keep-order", "--apply",
    ],
    "route-story-film": ["route-story-film", "--profile", "t"],
    "photos generate": ["photos", "generate"],
    "photos ingest": ["photos", "ingest", "/card", "--journey", "j", "--day", "1"],
    "photos sort": ["photos", "sort", "/in"],
    "photos develop": ["photos", "develop", "/a.jpg"],
    "photos reel": ["photos", "reel", "/a.jpg", "--out", "/o.mp4"],
    "photos daylight-timelapse": ["photos", "daylight-timelapse", "/a.jpg", "--out", "/o.mp4"],
    "photos astro": ["photos", "astro", "/a", "--output-dir", "/o"],
    "photos night": ["photos", "night", "--workspace", "/w", "--brand", "b", "--project", "p"],
    "photos astro-combine": ["photos", "astro-combine", "/a", "--out", "/o"],
    "photos batch": ["photos", "batch", "--start", "2026-12-01", "--end", "2026-12-07"],
}  # fmt: skip


def _parser():
    from gomoveshift.cli import _build_parser

    return _build_parser()


def _subcommands(parser):
    import argparse

    for action in parser._actions:  # noqa: SLF001 -- argparse keeps them only here
        if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
            return action.choices
    return {}


@pytest.mark.parametrize("name", sorted(RENDER_ARGV))
def test_every_render_path_is_judged_as_a_render(name):
    assert rg.command_kind(_parser().parse_args(RENDER_ARGV[name])) == "render"


@pytest.mark.parametrize("name", sorted(RENDER_ARGV))
def test_every_render_path_is_refused_by_cli_main_before_its_handler(name, monkeypatch, capsys):
    from gomoveshift import cli

    argv = RENDER_ARGV[name]
    monkeypatch.setattr("sys.argv", ["gomoveshift", *argv])
    seen = []
    monkeypatch.setattr(rg, "refusal", lambda kind, **kw: seen.append(kind) or "main has merges")
    monkeypatch.setattr(rg, "alert_once", lambda *a, **k: None)
    called = []
    monkeypatch.setitem(cli._COMMAND_MAP, argv[0], lambda *a: called.append(a) or 0)
    assert cli.main() == rg.EXIT_REFUSED
    assert seen == ["render"] and not called


def test_a_render_path_is_covered_for_every_render_command():
    """No render command without a gated command line above."""
    covered = {
        argv[0] if argv[0] != "photos" else f"photos {argv[1]}" for argv in RENDER_ARGV.values()
    }
    assert covered == set(rg.RENDER_COMMANDS) | {f"photos {s}" for s in rg.PHOTOS_RENDER_COMMANDS}


@pytest.mark.parametrize(
    "argv",
    [
        ["day-reels", "pending", "--json"],
        ["day-reels", "record-approval", "--project", "p", "--apply"],
        ["day-reels", "discard", "--project", "p"],
        ["photos", "publish", "--captions", "/c.yaml"],
        ["photos", "status"],
    ],
)
def test_reads_and_decisions_are_not_renders(argv):
    assert rg.command_kind(_parser().parse_args(argv)) != "render"


def test_every_cli_command_is_classified_so_a_new_render_cannot_skip_the_gate():
    """A new top-level command or ``photos`` sub-command fails here until it is put in
    RENDER_COMMANDS (gated) or, deliberately, in a non-render set."""
    commands = _subcommands(_parser())
    sets = (rg.RENDER_COMMANDS, rg.POST_COMMANDS, rg.OTHER_COMMANDS)
    for name in commands:
        assert sum(name in s for s in sets) == 1, f"classify CLI command {name!r} in release_guard"
    assert set().union(*sets) == set(commands), "release_guard names a command the CLI lacks"
    photos = _subcommands(commands["photos"])
    psets = (rg.PHOTOS_RENDER_COMMANDS, rg.PHOTOS_OTHER_COMMANDS)
    for name in photos:
        assert sum(name in s for s in psets) == 1, f"classify `photos {name}` in release_guard"
    assert set().union(*psets) == set(photos)
    assert "photos" in rg.OTHER_COMMANDS  # judged per sub-command


#: Every ``python -m`` entry point in the package besides ``cli``: gated renders call
#: ``release_guard.exit_if_refused``; every other one says why it is not a render.
MAIN_MODULES = {
    "gomoveshift/__main__.py": "cli.main, gated by release_guard.main_gate",
    "gomoveshift/cli/__init__.py": "cli.main, gated by release_guard.main_gate",
    "gomoveshift/pipeline/route_story/film.py": "GATED",
    "gomoveshift/analysis/shorts_extractor.py": "GATED",
    "gomoveshift/pipeline/metricool_csv_audit.py": "audits a CSV",
    "gomoveshift/pipeline/redrive_ost.py": "rewrites a saved state's OST text; encodes nothing",
    "gomoveshift/pipeline/thumbnail_text_overlay.py": "manual thumbnail-styling helper; no video",
    "gomoveshift/pipeline/route_story/continuity.py": "checks rendered frames",
    "gomoveshift/pipeline/graph_doc.py": "writes the pipeline graph doc",
    "gomoveshift/publishing/token_expiry.py": "reads token expiry",
    "gomoveshift/publishing/day_reel_cpu.py": "child of `day-reels run`, gated in its parent",
    "gomoveshift/publishing/day_reel_text_check.py": "plans text placement; encodes nothing",
    "gomoveshift/publishing/reel_quote.py": "picks and writes a reel's quote record; encodes nothing",
    "gomoveshift/tracking/volume.py": "lists low-view shorts",
    "gomoveshift/hostworker/__main__.py": "spools jobs; each runs `python -m gomoveshift`",
    "gomoveshift/hostworker/launch.py": "runs one spooled `python -m gomoveshift` job",
    "gomoveshift/heavy_jobs.py": "the heavy-job gate's own CLI; runs a side job, never a render",
}


def test_every_python_m_entry_point_is_gated_or_named_as_not_a_render():
    import re

    root = Path(rg.__file__).resolve().parents[1]
    found = {
        p.relative_to(root).as_posix()
        for p in (root / "gomoveshift").rglob("*.py")
        if re.search(r"^if __name__ == [\"']__main__[\"']:", p.read_text(encoding="utf-8"), re.M)
    }
    assert found == set(MAIN_MODULES), "classify each `__main__` module in MAIN_MODULES"
    for path, why in MAIN_MODULES.items():
        if why == "GATED":
            text = (root / path).read_text(encoding="utf-8")
            main_block = text[text.rindex("if __name__ == ") :]
            assert 'exit_if_refused("render")' in main_block, f"{path} renders ungated"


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
