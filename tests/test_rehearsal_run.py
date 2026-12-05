"""``rehearse`` on the synthetic day: every step passes end to end with nothing posted
anywhere, each platform posts at or after the slot, and the live queue is refused."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from gomoveshift.config import Config
from gomoveshift.publishing.rehearsal.fixture import brand_now, build_fixture_day
from gomoveshift.publishing.rehearsal.run import Options, rehearse
from gomoveshift.publishing.rehearsal.sandbox import LiveRefusedError


def _config() -> Config:
    cfg = Config()
    for platform in ("youtube", "instagram", "facebook"):
        setattr(cfg.drive, f"publishing_route_{platform}", "first_party")
    return cfg


NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _day(root: Path):
    today, zone = brand_now(NOW)
    return build_fixture_day(root, today=today, tz_name=zone)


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
