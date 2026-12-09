"""A photo reel goes out exactly as planned before the Approve: journal-day writes the
plan and keeps its developed stills, day-reels renders that plan and nothing else, and
a missing or changed plan is refused with a health incident, never re-planned."""

from __future__ import annotations

import ast
import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import cv2
import pytest

from gomoveshift.journal_day import build
from gomoveshift.pipeline.photos import reel_plan as rp
from gomoveshift.publishing import day_reels
from tests.test_day_reels import (  # noqa: F401 -- the two autouse fixtures apply here too
    CAPTION,
    DAY_10,
    _fake_ffprobe,
    _run,
    flag_without_a_font,
    phone_clip_as_shot,
)
from tests.test_journal_day import _save as _save_jpeg
from tests.test_photo_reel import _landscape

REEL_ID = "ireland-2026-11-day10"


def _stills(folder: Path, n=2, size=(900, 600)):
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(n):
        path = folder / f"PXL_{i}.png"
        cv2.imwrite(str(path), _landscape(0.3 + 0.4 * i, h=size[1], w=size[0], seed=i)[..., ::-1])
        paths.append(path)
    return paths


def _drop(tmp_path, quote=""):
    out = tmp_path / "day"
    doc = rp.make_plan(
        _stills(tmp_path / "originals"), out / build.REEL_STILLS_DIR, seconds=0.4, fps=10,
        quote=quote, allow_low_quality=True,
    )  # fmt: skip
    plan = rp.write_plan(doc, out / build.REEL_PLAN_NAME)
    inbox = tmp_path / "inbox"
    day_reels.drop_local_photo_reel(
        inbox, plan, out / build.REEL_STILLS_DIR, reel_id=REEL_ID, caption=CAPTION,
        recording_date="2026-11-25", journal_url=DAY_10, quote=quote,
    )  # fmt: skip
    return inbox, plan


def _plan_renderer(calls):
    """Checks the plan and its stills as the real one does, then writes a stand-in video."""

    def render(plan_path, stills_dir, output):
        doc = rp.load_plan(plan_path)
        rp.verify_stills(doc, stills_dir)
        calls.append(Path(plan_path))
        output.write_bytes(b"photo reel")
        return output

    return render


def _incidents():
    from gomoveshift.health.store import default_data_root, default_incidents_dir, load_all

    rows, _bad = load_all(default_incidents_dir(default_data_root()))
    return [r for r in rows if r["kind"] == day_reels.PLAN_REFUSED_KIND]


def test_a_planned_photo_reel_is_rendered_from_its_plan_and_queued(tmp_path):
    inbox, _plan = _drop(tmp_path)
    request = json.loads((inbox / f"{REEL_ID}.json").read_text())
    assert request["reel_plan_sha256"] == rp.sha256_file(_plan)
    assert (inbox / f"{REEL_ID}{day_reels.PHOTO_REEL_SUFFIX}" / rp.PLAN_NAME).is_file()
    rendered, sources = [], []

    def render(source, output, mask, **shown):
        sources.append(Path(source).name)
        output.write_bytes(b"blurred reel")
        return {"masked_frames": 1}

    outcomes, _ = _run(
        tmp_path, day_reels.LocalInbox(inbox), renderer=render,
        photo_reel_renderer=_plan_renderer(rendered),
        stills_place_check=lambda gps, place: ("County Cork", ""),
    )  # fmt: skip
    assert [o.state for o in outcomes] == ["enqueued"], outcomes
    assert len(rendered) == 1 and sources == ["photo-reel.mp4"]


def test_a_reel_whose_plan_folder_is_missing_is_refused_with_an_incident(tmp_path):
    inbox, _plan = _drop(tmp_path)
    import shutil

    shutil.rmtree(inbox / f"{REEL_ID}{day_reels.PHOTO_REEL_SUFFIX}")
    rendered = []
    outcomes, calls = _run(
        tmp_path, day_reels.LocalInbox(inbox), photo_reel_renderer=_plan_renderer(rendered)
    )
    assert [o.state for o in outcomes] == ["refused"]
    assert "renders only from the reel-plan.json" in outcomes[0].reason
    assert "health incident raised" in outcomes[0].reason
    assert rendered == [] and calls == []
    (row,) = _incidents()
    assert row["request"] == f"local:{REEL_ID}.json" and "never re-planned" in row["detail"]


def test_a_changed_plan_or_still_is_refused_never_rendered(tmp_path):
    inbox, _plan = _drop(tmp_path)
    folder = inbox / f"{REEL_ID}{day_reels.PHOTO_REEL_SUFFIX}"
    cv2.imwrite(str(folder / "02.png"), _landscape(0.9, h=600, w=900, seed=9)[..., ::-1])
    rendered = []
    outcomes, calls = _run(
        tmp_path, day_reels.LocalInbox(inbox), photo_reel_renderer=_plan_renderer(rendered)
    )
    assert [o.state for o in outcomes] == ["refused"]
    assert "02.png sha256" in outcomes[0].reason and calls == []

    # The plan itself edited after journal-day pinned it: refused before any render.
    inbox2, _ = _drop(tmp_path / "again")
    plan = inbox2 / f"{REEL_ID}{day_reels.PHOTO_REEL_SUFFIX}" / rp.PLAN_NAME
    doc = json.loads(plan.read_text())
    doc["stills"][0]["seconds"] = 9.0
    plan.write_text(json.dumps(doc))
    outcomes, calls = _run(
        tmp_path / "again", day_reels.LocalInbox(inbox2), photo_reel_renderer=_plan_renderer([])
    )
    assert [o.state for o in outcomes] == ["refused"]
    assert "the plan changed after it" in outcomes[0].reason and calls == []


def test_a_drive_request_naming_a_plan_is_refused(tmp_path):
    from tests.test_day_reels import FakeDrive, _request

    drive = FakeDrive({"day10.json": _request(reel_plan_sha256="a" * 64)})
    outcomes, calls = _run(tmp_path, drive)
    assert [o.state for o in outcomes] == ["refused"]
    assert "this source keeps none" in outcomes[0].reason
    assert drive.downloads == [] and calls == []


def test_the_quote_is_the_plans_or_the_hand_over_is_refused(tmp_path):
    out = tmp_path / "day"
    doc = rp.make_plan(
        _stills(tmp_path / "originals", n=1), out / "reel-stills", seconds=0.4, fps=10,
        quote="Plan quote.", allow_low_quality=True,
    )  # fmt: skip
    plan = rp.write_plan(doc, out / rp.PLAN_NAME)
    with pytest.raises(ValueError, match="is not the plan's"):
        day_reels.drop_local_photo_reel(
            tmp_path / "inbox", plan, out / "reel-stills", reel_id=REEL_ID, caption=CAPTION,
            recording_date="2026-11-25", journal_url=DAY_10, quote="Another quote.",
        )  # fmt: skip
    assert not (tmp_path / "inbox" / f"{REEL_ID}.json").exists()


def test_day_reels_cannot_render_a_photo_reel_except_from_a_plan():
    """Guard: the publishing side holds no route that analyses or plans stills. Its one
    photo reel render is ``reel_plan.render_from_plan``."""
    source = Path(day_reels.__file__).read_text(encoding="utf-8")
    names = {
        alias.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    words = {
        node.id if isinstance(node, ast.Name) else node.attr
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.Name, ast.Attribute))
    }
    for planner in ("render_reel", "plan_reel", "plan_shots", "analyse_still", "make_plan"):
        assert planner not in names and planner not in words, planner
    assert "render_from_plan" in names


# --- journal-day writes the plan before the Approve -------------------------


def test_journal_day_plans_the_reel_and_keeps_its_stills(tmp_path):
    folder = tmp_path / "photos"
    folder.mkdir()
    t0 = datetime(2025, 9, 20, 10, 0)
    for i, x in enumerate((0.3, 0.7)):
        # Sharp, large enough to need no upscale: the reel's quality gate applies here.
        taken = t0 + timedelta(minutes=10 * (1 - i))
        _save_jpeg(folder / f"IMG_{i}.jpg", _landscape(x, h=1560, w=2100, seed=i), taken)
    out = tmp_path / "out"
    result = build.run(
        folder, "# Day 12\n\nA calm day by the shore.", 12, out, "ireland-2026-11",
        hints={"country": "Ireland", "county": "Cork", "feature": "The shore"},
        reel_stills=["IMG_0.jpg", "IMG_1.jpg"], reel_quote="Slow down.", reel_seconds=0.4,
    )  # fmt: skip
    assert result.errors == [], result.errors
    doc = rp.load_plan(out / build.REEL_PLAN_NAME)
    # Capture-time order: IMG_1 was shot first.
    assert [e["source"]["file"] for e in doc["stills"]] == ["IMG_1.jpg", "IMG_0.jpg"]
    assert doc["order_rule"] == "capture time" and doc["quote"] == "Slow down."
    rp.verify_stills(doc, out / build.REEL_STILLS_DIR)
    assert any(w.startswith("reel: no GPS for 2 photo(s)") for w in result.warnings)
    assert all(e["gps"] is None for e in doc["stills"])


def test_journal_day_refuses_a_soft_reel_still_before_the_approve(tmp_path):
    folder = tmp_path / "photos"
    folder.mkdir()
    _save_jpeg(folder / "IMG_0.jpg", _landscape(0.5, h=600, w=900), datetime(2025, 9, 20, 10))
    result = build.run(
        folder, "# Day 12\n\nA calm day.", 12, tmp_path / "out", "ireland-2026-11",
        hints={"country": "Ireland"}, reel_stills=["IMG_0.jpg"],
    )  # fmt: skip
    assert any(e.startswith("reel plan:") and "too small" in e for e in result.errors)
    assert not (tmp_path / "out" / build.REEL_PLAN_NAME).exists()


def test_reel_stills_and_a_reel_video_are_one_reel_too_many():
    from gomoveshift.cli.handlers import journal_day as jd

    args = SimpleNamespace(reel_stills=["a.jpg"], reel_video=Path("r.mp4"), reel_video_id=None)
    with pytest.raises(ValueError, match="one reel, not two"):
        jd._build_options(args)


def test_the_hand_over_drops_the_plan_for_day_reels(tmp_path, monkeypatch):
    from gomoveshift.cli.handlers import day_reels as dr_cli
    from gomoveshift.cli.handlers import journal_day as jd

    out = tmp_path / "day"
    doc = rp.make_plan(
        _stills(tmp_path / "originals", n=1), out / build.REEL_STILLS_DIR, seconds=0.4, fps=10,
        allow_low_quality=True,
    )  # fmt: skip
    rp.write_plan(doc, out / build.REEL_PLAN_NAME)
    (out / "captions.json").write_text(json.dumps({"instagram": {"caption": "Day 10."}}))
    inbox = tmp_path / "inbox"
    monkeypatch.setattr(dr_cli, "local_inbox_dir", lambda: inbox)
    args = SimpleNamespace(
        trip="ireland-2026-11", day=10, reel_video=None, reel_stills=["PXL_0.png"],
        reel_title=None, recording_date="2026-11-25", no_used_ledger=True,
    )  # fmt: skip
    assert jd._hand_over_reel(build, args, out) == 0
    request = json.loads((inbox / f"{REEL_ID}.json").read_text())
    assert request["reel_plan_sha256"] == rp.sha256_file(out / build.REEL_PLAN_NAME)
    before = (inbox / f"{REEL_ID}.json").stat().st_mtime_ns
    # The same day run again keeps its hand-over: nothing rewritten, no error.
    assert jd._hand_over_reel(build, args, out) == 0
    assert (inbox / f"{REEL_ID}.json").stat().st_mtime_ns == before


def test_a_photo_reel_with_no_place_given_takes_the_days_county(tmp_path, monkeypatch):
    from gomoveshift.cli.handlers import day_reels as dr_cli
    from gomoveshift.cli.handlers import journal_day as jd

    out = tmp_path / "day"
    doc = rp.make_plan(
        _stills(tmp_path / "originals", n=1), out / build.REEL_STILLS_DIR, seconds=0.4, fps=10,
        allow_low_quality=True,
    )  # fmt: skip
    rp.write_plan(doc, out / build.REEL_PLAN_NAME)
    (out / "captions.json").write_text(json.dumps({"instagram": {"caption": "Day 10."}}))
    # The county floor: the notes named no place and no photo had GPS.
    (out / "run.json").write_text(
        json.dumps({"draft": {"country": "Ireland", "region": "Cork"}, "photos": []})
    )
    monkeypatch.setattr(dr_cli, "local_inbox_dir", lambda: tmp_path / "inbox")
    args = SimpleNamespace(
        trip="ireland-2026-11", day=10, reel_video=None, reel_stills=["PXL_0.png"],
        reel_title=None, recording_date="2026-11-25", no_used_ledger=True,
    )  # fmt: skip
    assert jd._hand_over_reel(build, args, out) == 0
    request = json.loads((tmp_path / "inbox" / f"{REEL_ID}.json").read_text())
    assert request["place"] == "County Cork"
    # day-reels shows a county with no GPS check (no still has GPS), by the geocoder's kind.
    county = ("County Cork", 51.9, -8.5, "boundary", "county")
    shown, note = day_reels.checked_place_from_stills(
        [None], request["place"], places_fn=lambda _: [county]
    )
    assert shown == "County Cork" and "without a GPS check" in note


def _reel_only_args(folder, **kw):
    fields = dict(
        photos=folder, notes=folder / "notes.txt", trip="ireland-2026-11", day=10,
        out=None, apply=True, reel_only=True, reel_stills=["IMG_0.jpg", "IMG_1.jpg"],
        reel_keep_order=True, reel_video=None, reel_video_id=None, reel_title=None,
        recording_date="2025-09-20", no_used_ledger=True, facts=None, heading=None,
        place=None, country=None, region=None, area=None, gazetteer=None,
    )  # fmt: skip
    return SimpleNamespace(**(fields | kw))


def test_reel_only_hands_over_just_the_reel_once(tmp_path, monkeypatch):
    """The worker's GMS reel step: after the day was saved (its captions.json and
    run.json beside the photos), only the reel goes, and a re-run adds nothing."""
    from gomoveshift.cli.handlers import day_reels as dr_cli
    from gomoveshift.cli.handlers import journal_day as jd
    from gomoveshift.journal_day import site

    folder = tmp_path / "photos"
    folder.mkdir()
    t0 = datetime(2025, 9, 20, 10, 0)
    for i, x in enumerate((0.3, 0.7)):
        taken = t0 + timedelta(minutes=10 * (1 - i))
        _save_jpeg(folder / f"IMG_{i}.jpg", _landscape(x, h=1560, w=2100, seed=i), taken)
    (folder / "notes.txt").write_text("A calm day.")
    args = _reel_only_args(folder)
    assert jd.cmd_journal_day(args) == 2  # No saved day beside it yet.
    out = tmp_path / "journal-day-10"
    out.mkdir()
    (out / "captions.json").write_text(json.dumps({"instagram": {"caption": "Day 10."}}))
    inbox = tmp_path / "inbox"
    monkeypatch.setattr(dr_cli, "local_inbox_dir", lambda: inbox)
    monkeypatch.setattr(site, "publish", lambda *a, **k: pytest.fail("saved the day"))
    assert jd.cmd_journal_day(args) == 0
    doc = rp.load_plan(out / build.REEL_PLAN_NAME)
    assert [e["source"]["file"] for e in doc["stills"]] == ["IMG_0.jpg", "IMG_1.jpg"]
    assert doc["order_rule"] == "as given"
    request = json.loads((inbox / f"{REEL_ID}.json").read_text())
    assert request["reel_plan_sha256"] == rp.sha256_file(out / build.REEL_PLAN_NAME)
    assert jd.cmd_journal_day(args) == 0  # Already handed over: nothing new, no error.
    assert sorted(p.name for p in inbox.iterdir() if p.suffix == ".json") == [f"{REEL_ID}.json"]
    assert not (out / "run.json").exists()  # Nothing of the day was built again.


def test_reel_only_needs_reel_stills_and_apply(tmp_path):
    from gomoveshift.cli.handlers import journal_day as jd

    folder = tmp_path / "photos"
    folder.mkdir()
    (folder / "notes.txt").write_text("x")
    assert jd.cmd_journal_day(_reel_only_args(folder, reel_stills=[])) == 2
    assert jd.cmd_journal_day(_reel_only_args(folder, apply=False)) == 2


def test_a_photo_reels_plan_holds_the_quote_with_its_attribution(tmp_path):
    """The plan fixes what is burned (the words, then the attribution) before the
    Approve; a request whose words and source do not give that is refused."""
    from _quote_helpers import quote_source

    from gomoveshift.publishing import reel_quote

    words, source = "Go on down to the sea", quote_source()
    out = tmp_path / "day"
    doc = rp.make_plan(
        _stills(tmp_path / "originals", n=1), out / "reel-stills", seconds=0.4, fps=10,
        quote=reel_quote.shown_text(words, source), allow_low_quality=True,
    )  # fmt: skip
    plan = rp.write_plan(doc, out / rp.PLAN_NAME)
    common = dict(
        reel_id=REEL_ID, caption=CAPTION, recording_date="2026-11-25", journal_url=DAY_10,
        quote=words,
    )  # fmt: skip
    with pytest.raises(ValueError, match="is not the plan's"):
        day_reels.drop_local_photo_reel(tmp_path / "inbox", plan, out / "reel-stills", **common)
    request = day_reels.drop_local_photo_reel(
        tmp_path / "inbox", plan, out / "reel-stills", quote_source=source, **common
    )
    sent = json.loads(request.read_text())
    assert sent["quote"] == words and sent["quote_source"] == source


def test_reel_only_refuses_an_explicit_route_reel(tmp_path, capsys):
    """--reel-only hands over the photo reel alone, so it never made the route film;
    asking for both used to drop --route-reel without a word."""
    from gomoveshift.cli.handlers import journal_day as jd

    folder = tmp_path / "photos"
    folder.mkdir()
    (folder / "notes.txt").write_text("x")
    assert jd.cmd_journal_day(_reel_only_args(folder, route_reel=True)) == 2
    out = capsys.readouterr().out
    assert "--reel-only" in out and "--route-reel" in out


def test_a_photo_reel_is_copied_without_its_folders_permission_bits(tmp_path, monkeypatch):
    """2026-12-09 (Dec 9): the hourly drain runs with RestrictSUIDSGID=yes, so copying
    the inbox folder's setgid bit onto the copy (shutil.copytree's copystat) was
    refused with EPERM and the day's reel was never rendered."""
    import os
    import shutil

    inbox = tmp_path / "inbox"
    source = inbox / f"ireland-day24{day_reels.PHOTO_REEL_SUFFIX}"
    source.mkdir(parents=True)
    (source / "01.png").write_bytes(b"png")
    (source / "reel-plan.json").write_text("{}")

    def refused(*_a, **_k):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(shutil, "copystat", refused)
    monkeypatch.setattr(os, "chmod", refused)
    copy = day_reels.LocalInbox(inbox).fetch_photo_reel("ireland-day24", tmp_path / "work")
    assert sorted(p.name for p in copy.iterdir()) == ["01.png", "reel-plan.json"]
    assert (copy / "01.png").read_bytes() == b"png"
