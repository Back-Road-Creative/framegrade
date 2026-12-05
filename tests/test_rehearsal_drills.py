"""``gomoveshift rehearse`` and ``gomoveshift drill`` on the synthetic day: the rehearsal
passes end to end with nothing posted anywhere, each drill gives its known verdict, and
the photo-placement judgement (pending its code) holds the owner's rules."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from gomoveshift.cli.handlers.rehearse import cmd_drill, cmd_rehearse
from gomoveshift.config import Config
from gomoveshift.publishing import day_reels
from gomoveshift.publishing.rehearsal import drills
from gomoveshift.publishing.rehearsal.fixture import brand_now, build_fixture_day
from gomoveshift.publishing.rehearsal.run import Options, rehearse
from gomoveshift.publishing.rehearsal.sandbox import LiveRefusedError

#: The site read the drills fault (conftest makes every journal day public for the rest).
_REAL_JOURNAL_DAY_PUBLIC = day_reels.journal_day_public


@pytest.fixture(autouse=True)
def the_fake_site_decides_whether_a_day_is_public(monkeypatch):
    monkeypatch.setattr(day_reels, "journal_day_public", _REAL_JOURNAL_DAY_PUBLIC)


#: Each drill's verdict on this build. A change here is a behaviour change: say why.
EXPECTED = {
    "control": True,
    "approval_missing": True,
    "approval_old_format": True,
    "approval_other_render": True,
    "receipt_red": True,
    "text_refused_at_render": True,
    "photo_post_missing": True,
    "day_not_public_then_public": True,
    "day_never_public": True,
    "journal_link_403": True,
    "worker_down": True,
    "stale_install": True,
    "meta_rate_limit": True,
    "youtube_upload_error": True,
    "instagram_retry_loop": True,
    "first_comment_failing": True,
    "story_share_off": True,
    "youtube_split_slot": True,
    "cached_day_master_blur": True,
    "text_too_small_or_unbacked": True,
    # A long place line shrinks without a floor (#794 gives only the quote a minimum).
    "place_label_minimum_size": False,
    # The email approval flow is in workspaces (feat/email-approval): needs an adapter.
    "hand_edit_then_reply_fix": None,
    # No code in this package posts or checks a photo post's story (the media bridge
    # posts the photo); an open gap until a story path for photo posts exists.
    "story_missing_on_photo_post": False,
    # The placement code is on fix/pre-approve-artifacts, not landed yet.
    "photo_notes_no_places_photos_down": None,
    "photo_foreign_gps_ignored": None,
}


def _config() -> Config:
    cfg = Config()
    for platform in ("youtube", "instagram", "facebook"):
        setattr(cfg.drive, f"publishing_route_{platform}", "first_party")
    return cfg


NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _day(root: Path):
    today, zone = brand_now(NOW)
    return build_fixture_day(root, today=today, tz_name=zone)


@pytest.fixture(scope="module")
def deadline(tmp_path_factory):
    """The slot the control books: every drill's alerts are judged against it."""
    day = _day(tmp_path_factory.mktemp("control"))
    result = drills.run_one(
        drills.ALL["control"], drills.Day(day.root, day.day_link, day.render, NOW), _config()
    )
    assert result.ok, result.actual
    return datetime.fromisoformat(result.slot_at)


def test_every_drill_has_its_expected_verdict_listed():
    assert set(EXPECTED) == set(drills.ALL)


@pytest.mark.parametrize("name", [d.name for d in drills.DRILLS if d.name != "control"])
def test_each_rehearsal_drill_gives_its_verdict(name, deadline, tmp_path):
    day = _day(tmp_path)
    found = drills.run_one(
        drills.ALL[name], drills.Day(day.root, day.day_link, day.render, NOW, deadline), _config()
    )
    assert found.ok is EXPECTED[name], f"{name}: {found.actual} | alert: {found.alert}"
    assert found.slot_at == deadline.isoformat() or found.slot_at


@pytest.mark.parametrize("name", [d.name for d in drills.UNIT_DRILLS])
def test_each_unit_drill_gives_its_verdict(name, tmp_path):
    found = drills.run_one(drills.ALL[name], drills.Day(tmp_path, "", None, NOW), _config())
    assert found.ok is EXPECTED[name], found.actual
    assert found.level == "unit"


def test_the_rehearsal_passes_on_the_synthetic_day_and_posts_nothing_real(tmp_path):
    day = _day(tmp_path)
    report = rehearse(day.day_link, day.root, _config(), Options(render=day.render, start=NOW))
    assert report.ok, [s for s in report.steps if s.ok is False]
    assert set(report.posted_at) == {"facebook", "instagram", "youtube"}
    assert {s.name for s in report.steps} >= {"no false alarms", "never twice", "stories"}
    assert all(_when(at) >= _when(report.slot_at) for at in report.posted_at.values())


def _when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def test_the_rehearsal_refuses_the_live_queue(tmp_path):
    cfg = _config()
    cfg.seo.storage_path = str(tmp_path)
    with pytest.raises(LiveRefusedError):
        rehearse("https://example.invalid/journeys/x/#day-1", tmp_path, cfg, Options())


def _args(**kw):
    base = dict(day_link=None, data_root=None, render=None, start=NOW.isoformat(),
                drain_minute=None, json=True, fault=None, all=False, keep=False)  # fmt: skip
    base.update(kw)
    return SimpleNamespace(**base)


def test_rehearse_cli_prints_a_passing_json_report(capsys):
    assert cmd_rehearse(_args(), _config()) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["schema"] == "gms.rehearsal/v1" and report["ok"] is True


def test_drill_cli_runs_unit_drills_and_lists_pending_ones(capsys):
    assert cmd_drill(_args(fault="cached_day_master_blur"), _config()) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["ok"] is True and shown["drills"][0]["verdict"] == "PASS"
    assert cmd_drill(_args(fault="photo_foreign_gps_ignored"), _config()) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["pending"] == ["photo_foreign_gps_ignored"]
    assert cmd_drill(_args(fault="story_missing_on_photo_post"), _config()) == 1


def test_drill_cli_refuses_an_unknown_drill_or_a_copy_without_its_day(capsys):
    assert cmd_drill(_args(fault="no-such-drill"), _config()) == 2
    assert cmd_drill(_args(fault="control", data_root="/x"), _config()) == 2
    assert cmd_rehearse(_args(data_root="/x"), _config()) == 2
    assert cmd_rehearse(_args(start="2026-12-05T02:00:00"), _config()) == 2


# --- the photo-placement judgement --------------------------------------------------

COUNTY = "Base County"  # what the journey config names in a real run


def _photo(name, at, label, gps=None, source=None):
    return {"name": name, "captured_at": at, "label": label, "gps": gps, "gps_source": source}


def test_placement_with_no_places_in_the_notes_is_the_county_in_order_flagged():
    placed = [
        _photo("a.jpg", "2026-12-04T09:00:00+00:00", COUNTY),
        _photo("b.jpg", "2026-12-04T10:00:00+00:00", COUNTY),
    ]
    problems = drills.check_photo_placement(
        placed, notes="A long day, rain all morning.", journey_county=COUNTY,
        preview={"county_only": True},
    )  # fmt: skip
    assert problems == []


def test_placement_problems_are_each_named():
    placed = [
        _photo("b.jpg", "2026-12-04T10:00:00+00:00", "Glenwood"),
        _photo("a.jpg", "2026-12-04T09:00:00+00:00", "Springfield", (1.0, 2.0), "email"),
    ]
    problems = drills.check_photo_placement(
        placed, notes="A long day.", journey_county=COUNTY, preview={}, stalled=True,
        posted_wrong_place=True,
    )  # fmt: skip
    text = " | ".join(problems)
    assert "capture-time order" in text
    assert "'Glenwood' is not in the notes" in text
    assert "came from email, which is ignored" in text
    assert '"county only"' in text and "stalled" in text and "wrong place" in text


def test_placement_accepts_a_noted_place_or_camera_gps():
    placed = [
        _photo("a.jpg", "2026-12-04T09:00:00+00:00", "Glenwood"),
        _photo("b.jpg", "2026-12-04T10:00:00+00:00", "Riverton", (1.0, 2.0), "camera"),
    ]
    problems = drills.check_photo_placement(
        placed, notes="Coffee in Glenwood first.", journey_county=COUNTY, preview={}
    )
    assert problems == []


class _Flow(drills.EmailApprovalFlow):
    def __init__(self, obeys: bool):
        self.obeys = obeys
        self.sent = [{"order": ["p1", "p2", "p3"], "text": "Day text.", "sent_at": "t0"}]

    def preview(self):
        return dict(self.sent[-1])

    def hand_edit(self, order, text):
        self.sent[-1] = {**self.sent[-1], "order": list(order), "text": text}

    def reply(self, text):
        if self.obeys:
            self.sent.append({**self.sent[-1], "sent_at": "t1"})
            return {"refused": True, "reason": "edited by hand; reply fixes are refused"}
        current = self.sent[-1]
        self.sent[-1] = {**current, "order": current["order"][::-1], "text": "Rewritten."}
        return {"refused": False, "reason": ""}

    def previews(self):
        return list(self.sent)


def test_a_flow_that_refuses_the_fix_and_keeps_the_hand_edit_passes():
    assert drills.check_hand_edit_then_fix(_Flow(obeys=True)) == []


def test_a_flow_that_applies_the_fix_over_the_hand_edit_fails_on_every_count():
    problems = " | ".join(drills.check_hand_edit_then_fix(_Flow(obeys=False)))
    assert "not refused" in problems and "order changed" in problems
    assert "text changed" in problems and "no new preview" in problems


def test_a_drill_reads_a_render_in_the_copy_from_its_own_copy(tmp_path):
    from gomoveshift.cli.handlers.rehearse import _in_copy

    copy, mine = tmp_path / "copy", tmp_path / "work" / "receipt_red"
    (copy / "render").mkdir(parents=True)
    assert _in_copy(copy / "render" / "a.mp4", copy, mine) == mine / "render" / "a.mp4"
    assert _in_copy(tmp_path / "b.mp4", copy, mine) == tmp_path / "b.mp4"
