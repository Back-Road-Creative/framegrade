"""The operator hold means "nothing goes out": it stops the publishAt writes too (2026-12-04).

Before: ``lf_schedule_guard.enforce_scheduled`` (Phase D's read-back and health rule 18) and
``replace_scheduled.advance`` set ``publishAt`` on private scheduled videos with no hold check,
registered as NOT gated. Now both ask ``operator_hold.publish_hold``: a held run leaves
``publishAt`` (and, for a replace, the old video and the playlist) as it is and reports it held.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from gomoveshift import operator_hold as ph
from gomoveshift.health import lf_schedule
from gomoveshift.pipeline import replace_scheduled as rs
from gomoveshift.pipeline.drive_phases import lf_schedule_guard as guard

NOW = datetime(2030, 1, 9, 12, 0, tzinfo=timezone.utc)
SLOT = datetime(2030, 1, 13, 19, 0, tzinfo=timezone.utc)


class FakeYT:
    def __init__(self, publish_at=None):
        self.st = {"privacy": "private", "publish_at": publish_at, "upload_status": "uploaded",
                   "processing_status": "succeeded"}  # fmt: skip
        self.updates = []

    def video_upload_state(self, vid):
        return dict(self.st)

    def update_privacy(self, vid, *, privacy, publish_at=None):
        self.updates.append((vid, privacy, publish_at))
        self.st.update(privacy="private", publish_at=publish_at)


@pytest.fixture
def homes(tmp_path, monkeypatch):
    monkeypatch.setenv("GMS_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("GMS_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("GMS_INTERMEDIATE_DIR", raising=False)
    monkeypatch.delenv(ph.STAGES_ROOT_ENV, raising=False)
    return tmp_path


def _hold_everything(homes: Path) -> Path:
    path = homes / "cfg" / ph.GLOBAL_HOLD_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("stop\n")
    return path


def test_a_global_hold_leaves_the_publish_time_alone_and_says_held(homes):
    hold = _hold_everything(homes)
    yt = FakeYT(publish_at=None)
    with pytest.raises(guard.LfScheduleHeldError) as err:
        guard.enforce_scheduled(yt, video_id="v", want=SLOT, now=NOW)
    assert yt.updates == [] and yt.st["publish_at"] is None
    assert str(hold) in err.value.hold and "LF_SCHEDULE_HELD" in str(err.value)
    assert isinstance(err.value, ph.PublishHeldError)  # Phase D stops as for any held publish
    hold.unlink()
    assert guard.enforce_scheduled(yt, video_id="v", want=SLOT, now=NOW) == SLOT
    assert yt.updates == [("v", "private", SLOT)]


def test_the_drives_own_hold_stops_its_read_back_only(homes):
    stages = homes / "out" / "_stages"
    stages.mkdir(parents=True)
    (stages / "no-auto-resume").write_text("receipts first\n")
    yt = FakeYT()
    with pytest.raises(guard.LfScheduleHeldError):
        guard.verify_record(
            yt, {"video_id": "v", "publish_at": SLOT.isoformat()}, now=NOW,
            project="galley", stages_dirs=[stages],
        )  # fmt: skip
    assert yt.updates == []
    guard.verify_record(yt, {"video_id": "v", "publish_at": SLOT.isoformat()}, now=NOW,
                        project="kinsale")  # fmt: skip
    assert yt.updates == [("v", "private", SLOT)]


def test_a_held_slot_that_already_reads_scheduled_is_untouched_and_passes(homes):
    _hold_everything(homes)
    yt = FakeYT(publish_at=SLOT)
    assert guard.enforce_scheduled(yt, video_id="v", want=SLOT, now=NOW) == SLOT
    assert yt.updates == []


def test_health_rule_18_reports_a_held_slot_instead_of_setting_it(homes):
    _hold_everything(homes)
    yt = FakeYT(publish_at=None)
    booking = SimpleNamespace(slot_at=SLOT, video_id="v", region="ireland", project="galley")
    rows, healed = lf_schedule.slot_rows([booking], yt, NOW, NOW.isoformat(), [])
    assert yt.updates == [] and healed == []
    (row,) = rows
    assert "held, not set" in row["why"] and "operator hold" in row["why"]


def _replace_plan(plan_dir: Path, state: str) -> None:
    old = {"video_id": "old2", "publish_at": (NOW + timedelta(days=30)).isoformat(),
           "playlist_id": "PL1", "title": "Old"}  # fmt: skip
    rs.write_plan(plan_dir, {
        "schema": rs.REPLACE_PLAN_SCHEMA, "kept": {}, "replace": {"2": old},
        "progress": {"2": {"old_id": "old2", "new_id": "new2", "state": state}},
    })  # fmt: skip


@pytest.mark.parametrize("state", [rs.UPLOADED, rs.OLD_DELETED])
def test_a_held_replace_changes_nothing_on_youtube(homes, monkeypatch, state):
    plan_dir = homes / "out"
    _replace_plan(plan_dir, state)
    before = (plan_dir / rs.REPLACE_PLAN_FILENAME).read_text()
    _hold_everything(homes)
    yt = MagicMock()
    old = rs.replace_map(rs.load_plan(plan_dir))[2]
    got = rs.advance(
        yt, lf=2, old=old, plan_dir=plan_dir, state=SimpleNamespace(youtube_uploads={}),
        save_state=lambda s: None, now=NOW, ledger_path=homes / "ledger.json",
        book=lambda rec: None, project="galley",
    )  # fmt: skip
    assert got == rs.HELD
    assert yt.update_privacy.call_count == 0 and yt.delete_video.call_count == 0
    assert yt.add_to_playlist.call_count == 0
    assert (plan_dir / rs.REPLACE_PLAN_FILENAME).read_text() == before


def test_a_replace_moves_on_once_its_drive_hold_is_removed(homes, monkeypatch):
    plan_dir = homes / "out"
    _replace_plan(plan_dir, rs.OLD_DELETED)
    marker = plan_dir / "_stages" / "no-auto-resume"
    marker.parent.mkdir(parents=True)
    marker.write_text("look first\n")
    monkeypatch.setattr(rs, "swap_ledger_video_id", lambda *a: True)
    yt, booked = MagicMock(), []
    old = rs.replace_map(rs.load_plan(plan_dir))[2]
    kw = dict(
        lf=2,
        old=old,
        plan_dir=plan_dir,
        state=SimpleNamespace(youtube_uploads={}),
        save_state=lambda s: None,
        now=NOW,
        ledger_path=homes / "ledger.json",
        book=booked.append,
        project="galley",
    )
    assert rs.advance(yt, **kw) == rs.HELD and yt.update_privacy.call_count == 0
    marker.unlink()
    assert rs.advance(yt, **kw) == rs.DONE
    yt.update_privacy.assert_called_once()
    assert (
        json.loads((plan_dir / rs.REPLACE_PLAN_FILENAME).read_text())["progress"]["2"]["state"]
        == rs.DONE
    )
