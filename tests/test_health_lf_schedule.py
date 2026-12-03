"""Rule 18: every booked long-form slot ahead is really scheduled on YouTube.

The backstop to the upload's own read-back: a booked video with a missing or wrong
``publishAt`` is set in place; one that cannot go out at its slot, a video still
private after its slot, and a claim with no upload near its slot each file one
incident.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from gomoveshift.health import lf_schedule, run_check
from gomoveshift.health.store import load_all
from gomoveshift.pipeline import seo_slots

from test_lf_schedule_guard import FakeYT

NOW = datetime(2030, 1, 9, 12, 0, tzinfo=timezone.utc)
SLOT = NOW + timedelta(days=4)


def _b(video_id, slot, *, region="ireland", project="galley-head"):
    return SimpleNamespace(project=project, region=region, slot_at=slot, video_id=video_id)


def _rows(bookings, yt):
    notes = []
    rows, healed = lf_schedule.slot_rows(bookings, yt, NOW, NOW.isoformat(), notes)
    return rows, healed, notes


def test_a_correctly_scheduled_booking_is_quiet():
    yt = FakeYT(v={"publish_at": SLOT})
    assert _rows([_b("v", SLOT)], yt) == ([], [], [])
    assert yt.updates == []


def test_a_booking_without_its_publish_time_is_set_in_place():
    yt = FakeYT(v={"publish_at": None})
    rows, healed, notes = _rows([_b("v", SLOT)], yt)
    assert rows == [] and yt.videos["v"]["publish_at"] == SLOT
    assert healed == notes and "v" in healed[0]


def test_a_rejected_booking_files_one_incident():
    yt = FakeYT(v={"publish_at": SLOT, "upload_status": "rejected"})
    rows, _, _ = _rows([_b("v", SLOT), _b("v", SLOT)], yt)
    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "lf_slot_not_scheduled" and row["video_id"] == "v"
    assert "rejected" in row["why"] and yt.updates == []
    assert "galley-head" in lf_schedule.line(row)


def test_a_booked_video_youtube_no_longer_returns_files_an_incident():
    rows, _, _ = _rows([_b("gone", SLOT)], FakeYT())
    assert "no longer returns" in rows[0]["why"]


def test_a_video_still_private_after_its_slot_files_an_incident():
    past = NOW - timedelta(hours=3)
    rows, _, _ = _rows([_b("v", past)], FakeYT(v={"publish_at": past}))
    assert "still private after its slot" in rows[0]["why"]


def test_a_video_that_went_public_at_its_slot_is_quiet():
    past = NOW - timedelta(hours=3)
    assert _rows([_b("v", past)], FakeYT(v={"privacy": "public"}))[0] == []


def test_a_slot_just_passed_waits_for_youtube_to_flip_it():
    just = NOW - timedelta(minutes=10)
    assert _rows([_b("v", just)], FakeYT(v={"publish_at": just}))[0] == []


def test_a_claim_with_no_upload_near_its_slot_files_an_incident():
    near, far = NOW + timedelta(hours=40), NOW + timedelta(days=10)
    rows, _, _ = _rows([_b(None, near), _b(None, far)], FakeYT())
    assert [r["slot"] for r in rows] == [near.isoformat()]
    assert "nothing is uploaded" in rows[0]["why"]


def test_slots_outside_the_window_are_not_read():
    yt = FakeYT()
    out = _rows([_b("x", NOW + timedelta(days=60)), _b("y", NOW - timedelta(days=5))], yt)
    assert out == ([], [], [])


# ─── wired into health check ────────────────────────────────────────────


def _check(tmp_path, monkeypatch, bookings, yt, pushed):
    class Occ:
        def __init__(self, ledger, **kw):
            pass

        def bookings(self):
            return bookings

    monkeypatch.setattr(seo_slots, "Occupancy", Occ)
    monkeypatch.setattr(
        seo_slots,
        "waypost_cadence",
        lambda cfg: SimpleNamespace(regions={"ireland"}, tz=timezone.utc),
    )
    cfg = SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path / "seo")))
    (tmp_path / "seo").mkdir(exist_ok=True)
    return run_check(
        cfg,
        incidents_dir=tmp_path / "inc",
        jobs_dir=tmp_path / "jobs",
        code_root=tmp_path,
        staging_sha="abc",
        ledger_path=tmp_path / "seo" / ".content_ledger.json",
        now=NOW,
        notify_fn=lambda event, data, text: pushed.append((event, text)) or True,
        youtube_fn=lambda: yt,
        versions_fn=lambda: (None, None),
    )


def test_health_check_files_pushes_and_resolves_an_unscheduled_slot(tmp_path, monkeypatch):
    yt = FakeYT(v={"publish_at": SLOT, "upload_status": "rejected"})
    pushed = []
    out = _check(tmp_path, monkeypatch, [_b("v", SLOT)], yt, pushed)
    keys = [k for k in out["new"] if k.startswith("lf_slot_not_scheduled")]
    assert len(keys) == 1
    assert [e for e, _ in pushed if e == "health_lf_slot_not_scheduled"]
    assert any("rejected" in t for _, t in pushed)

    yt.videos["v"]["upload_status"] = "uploaded"  # fixed by hand: the row closes
    out = _check(tmp_path, monkeypatch, [_b("v", SLOT)], yt, [])
    assert keys[0] in out["resolved"]


def test_health_check_heals_a_missing_publish_time_and_files_nothing(tmp_path, monkeypatch):
    yt = FakeYT(v={"publish_at": None})
    out = _check(tmp_path, monkeypatch, [_b("v", SLOT)], yt, [])
    assert not [k for k in out["new"] if k.startswith("lf_slot_not_scheduled")]
    assert yt.videos["v"]["publish_at"] == SLOT
    assert any("rule 18 set v" in n for n in out["notes"])


def test_a_youtube_read_that_fails_keeps_open_rows_open(tmp_path, monkeypatch):
    yt = FakeYT(v={"publish_at": SLOT, "upload_status": "rejected"})
    _check(tmp_path, monkeypatch, [_b("v", SLOT)], yt, [])

    class Broken:
        def video_upload_state(self, vid):
            raise OSError("network down")

    out = _check(tmp_path, monkeypatch, [_b("v", SLOT)], Broken(), [])
    assert out["resolved"] == []
    assert any("rule 18 not evaluated" in n for n in out["notes"])
    rows, _ = load_all(tmp_path / "inc")
    assert [r for r in rows if r["kind"] == "lf_slot_not_scheduled" and not r.get("resolved_at")]


def test_a_booked_video_still_processing_near_its_slot_files_an_incident():
    near = NOW + timedelta(hours=40)
    rows, _, _ = _rows([_b("v", near)], FakeYT(v={"publish_at": near}))
    assert len(rows) == 1 and "still processing it 40 h before its slot" in rows[0]["why"]
    done = FakeYT(v={"publish_at": near, "processing_status": "succeeded"})
    assert _rows([_b("v", near)], done)[0] == []


def test_a_booked_video_still_processing_far_from_its_slot_is_quiet():
    assert _rows([_b("v", SLOT)], FakeYT(v={"publish_at": SLOT}))[0] == []
