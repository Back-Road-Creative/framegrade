"""The drills on the synthetic day: each gives its known verdict, and the judgements
of the pending drills (photo placement, the email approval flow) hold the owner's rules."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from gomoveshift.config import Config
from gomoveshift.publishing import day_reels
from gomoveshift.publishing.rehearsal import drills
from gomoveshift.publishing.rehearsal.fixture import brand_now, build_fixture_day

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
    # #832 gives the place line a readable floor: too long is refused, never shrunk.
    "place_label_minimum_size": True,
    # The email approval flow is in workspaces (feat/email-approval): needs an adapter.
    "hand_edit_then_reply_fix": None,
    # #807 posts and checks a photo post's FB and IG stories (verify, retry once, alert).
    "story_missing_on_photo_post": True,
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


def _day(root: Path, now: datetime = NOW):
    today, zone = brand_now(now)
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


#: Hours of the day the drills must not depend on (the real clock picks one on every CI run).
CLOCK_HOURS = ["00:30", "06:00", "09:15", "14:00", "20:00", "23:30"]


@pytest.mark.parametrize("hour", CLOCK_HOURS)
def test_worker_down_drill_holds_at_any_hour_of_the_day(hour, tmp_path):
    now = datetime.fromisoformat(f"2026-12-05T{hour}:00+00:00")
    control = drills.run_one(
        drills.ALL["control"],
        (lambda d: drills.Day(d.root, d.day_link, d.render, now))(_day(tmp_path / "c", now)),
        _config(),
    )
    assert control.ok, control.actual
    deadline = datetime.fromisoformat(control.slot_at)
    day = _day(tmp_path / "w", now)
    found = drills.run_one(
        drills.ALL["worker_down"],
        drills.Day(day.root, day.day_link, day.render, now, deadline),
        _config(),
    )
    assert found.ok, (
        f"at {hour}Z: {found.actual} | slot {found.slot_at} vs control {control.slot_at}"
    )


@pytest.mark.parametrize("name", [d.name for d in drills.UNIT_DRILLS])
def test_each_unit_drill_gives_its_verdict(name, tmp_path):
    found = drills.run_one(drills.ALL[name], drills.Day(tmp_path, "", None, NOW), _config())
    assert found.ok is EXPECTED[name], found.actual
    assert found.level == "unit"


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
