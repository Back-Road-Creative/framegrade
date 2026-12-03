"""A long-form upload counts as done only once YouTube shows it scheduled for its slot.

The read-back runs right after every long-form upload and before the booking: a
missing or wrong ``publishAt`` is set and read again, an overrun slot moves to a
fresh one, and a video that is gone, rejected or already public stops the run
with ``LF_SCHEDULE_UNVERIFIED`` and is never booked.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from gomoveshift.pipeline.drive_phases import external_systems_coordinator as esc
from gomoveshift.pipeline.drive_phases import lf_schedule_guard as guard
from gomoveshift.pipeline.drive_phases.lf_schedule_guard import LfScheduleUnverifiedError

from _state_helpers import make_state

REAL_LF_SCHEDULE_VERIFY = True

NOW = datetime(2030, 1, 9, 12, 0, tzinfo=timezone.utc)
SLOT = datetime(2030, 1, 13, 19, 0, tzinfo=timezone.utc)
LATER = datetime(2030, 1, 20, 19, 0, tzinfo=timezone.utc)


class FakeYT:
    """A YouTube that keeps each video's status; ``update_privacy`` changes it."""

    def __init__(self, **videos):
        self.videos = {
            vid: {
                "privacy": "private",
                "publish_at": None,
                "upload_status": "uploaded",
                "rejection_reason": None,
                "failure_reason": None,
                "processing_status": "processing",
                **st,
            }
            for vid, st in videos.items()
        }
        self.updates = []
        self.sticky = True

    def video_upload_state(self, vid):
        st = self.videos.get(vid)
        return dict(st) if st is not None else None

    def update_privacy(self, vid, *, privacy, publish_at=None):
        self.updates.append((vid, privacy, publish_at))
        if self.sticky:
            self.videos[vid]["privacy"] = "private" if publish_at else privacy
            self.videos[vid]["publish_at"] = publish_at


# ─── the guard ──────────────────────────────────────────────────────────


def test_a_video_scheduled_for_its_slot_passes_untouched():
    yt = FakeYT(v={"publish_at": SLOT})
    assert guard.enforce_scheduled(yt, video_id="v", want=SLOT, now=NOW) == SLOT
    assert yt.updates == []


@pytest.mark.parametrize("got", [None, SLOT + timedelta(hours=1), SLOT - timedelta(days=7)])
def test_a_missing_or_wrong_publish_time_is_set_and_read_back(got):
    yt = FakeYT(v={"publish_at": got})
    assert guard.enforce_scheduled(yt, video_id="v", want=SLOT, now=NOW) == SLOT
    assert yt.updates == [("v", "private", SLOT)]
    assert yt.videos["v"]["publish_at"] == SLOT


def test_an_unlisted_upload_is_made_private_and_scheduled():
    yt = FakeYT(v={"privacy": "unlisted"})
    guard.enforce_scheduled(yt, video_id="v", want=SLOT, now=NOW)
    assert yt.videos["v"]["privacy"] == "private"


@pytest.mark.parametrize(
    "state, why",
    [
        ({"upload_status": "rejected", "rejection_reason": "duplicate"}, "rejected (duplicate)"),
        ({"upload_status": "failed", "failure_reason": "codec"}, "failed (codec)"),
        ({"processing_status": "failed"}, "processing failed"),
        ({"privacy": "public"}, "already public"),
    ],
)
def test_a_video_that_cannot_go_out_at_its_slot_is_refused_and_not_touched(state, why):
    yt = FakeYT(v={"publish_at": SLOT, **state})
    with pytest.raises(LfScheduleUnverifiedError, match="LF_SCHEDULE_UNVERIFIED video_id=v") as exc:
        guard.enforce_scheduled(yt, video_id="v", want=SLOT, now=NOW)
    assert why in str(exc.value)
    assert yt.updates == []


def test_a_video_youtube_no_longer_returns_is_refused():
    with pytest.raises(LfScheduleUnverifiedError, match="no longer returns"):
        guard.enforce_scheduled(FakeYT(), video_id="gone", want=SLOT, now=NOW)


def test_an_overrun_slot_moves_to_the_next_free_one():
    yt = FakeYT(v={"publish_at": NOW - timedelta(hours=1)})
    seen = []
    got = guard.enforce_scheduled(
        yt,
        video_id="v",
        want=NOW - timedelta(hours=1),
        now=NOW,
        resolve=lambda now: seen.append(now) or LATER,
    )
    assert got == LATER and seen == [NOW]
    assert yt.videos["v"]["publish_at"] == LATER


def test_an_overrun_slot_with_no_later_slot_is_refused():
    yt = FakeYT(v={"publish_at": NOW - timedelta(hours=1)})
    with pytest.raises(LfScheduleUnverifiedError, match="has passed"):
        guard.enforce_scheduled(yt, video_id="v", want=NOW - timedelta(hours=1), now=NOW)
    with pytest.raises(LfScheduleUnverifiedError, match="has passed"):
        guard.enforce_scheduled(
            yt, video_id="v", want=NOW - timedelta(hours=1), now=NOW, resolve=lambda now: None
        )
    assert yt.updates == []


def test_a_video_that_already_went_public_at_its_slot_is_left_alone():
    yt = FakeYT(v={"privacy": "public"})
    past = NOW - timedelta(days=3)
    assert guard.enforce_scheduled(yt, video_id="v", want=past, now=NOW) == past
    assert yt.updates == []


def test_a_slot_that_does_not_stick_is_refused():
    yt = FakeYT(v={"publish_at": None})
    yt.sticky = False
    with pytest.raises(LfScheduleUnverifiedError, match="after setting the slot"):
        guard.enforce_scheduled(yt, video_id="v", want=SLOT, now=NOW)


def test_verify_record_writes_the_moved_slot_back():
    yt = FakeYT(v={"publish_at": NOW - timedelta(minutes=5)})
    rec = {"video_id": "v", "publish_at": (NOW - timedelta(minutes=5)).isoformat()}
    guard.verify_record(yt, rec, now=NOW, resolve=lambda now: LATER)
    assert rec["publish_at"] == LATER.isoformat()
    assert rec["schedule_verified_at"] == NOW.isoformat()


def test_verify_record_leaves_a_record_without_a_slot():
    rec = {"video_id": "v"}
    assert guard.verify_record(FakeYT(), rec, now=NOW) == {"video_id": "v"}


# ─── the uploader's read ────────────────────────────────────────────────


def test_uploader_reads_upload_and_processing_state():
    from gomoveshift.pipeline.drive_phases.youtube_uploader import YouTubeUploader

    svc = MagicMock()
    svc.videos().list().execute.return_value = {
        "items": [
            {
                "id": "a",
                "status": {
                    "privacyStatus": "private",
                    "publishAt": "2030-01-13T19:00:00Z",
                    "uploadStatus": "rejected",
                    "rejectionReason": "duplicate",
                },
                "processingDetails": {"processingStatus": "terminated"},
            }
        ]
    }
    yt = YouTubeUploader.__new__(YouTubeUploader)
    yt._build_service = lambda: svc
    got = yt.video_upload_state("a")
    assert got == {
        "privacy": "private",
        "publish_at": SLOT,
        "upload_status": "rejected",
        "rejection_reason": "duplicate",
        "failure_reason": None,
        "processing_status": "terminated",
    }
    svc.videos().list.assert_called_with(part="status,processingDetails", id="a")
    svc.videos().list().execute.return_value = {"items": []}
    assert yt.video_upload_state("a") is None


# ─── the upload loop ────────────────────────────────────────────────────


def _schedule(*slots):
    return SimpleNamespace(
        lf_slots=[SimpleNamespace(datetime_est=s.isoformat(), date=s.date()) for s in slots]
    )


def _run_loop(tmp_path, schedule, yt, *, n=None, insert=None, book=None, state=None):
    n = n if n is not None else len(schedule.lf_slots)
    state = state if state is not None else make_state()
    saved = []
    if insert is None:
        insert = MagicMock(
            side_effect=lambda **kw: {
                "video_id": f"v{kw['lf'].index}",
                "publish_at": kw["publish_at"].isoformat(),
            }
        )
    book = book or MagicMock()
    with (
        patch.object(esc, "_resolve_youtube_uploader_class", return_value=lambda: yt),
        patch.object(esc, "_upload_lf_to_youtube", insert),
        patch.object(esc, "_book_lf_upload_in_ledger", book),
        patch.object(esc, "_upload_superlong_parts_to_youtube"),
    ):
        yt.set_operator_checklist_path = lambda p: None
        esc._upload_lfs_to_youtube(
            drive_plan=SimpleNamespace(
                regular_lfs=[SimpleNamespace(index=i) for i in range(1, n + 1)]
            ),
            regular_lf_paths=[f"/v/lf{i}.mp4" for i in range(1, n + 1)],
            metadata_per_lf={i: {"title": f"T{i}"} for i in range(1, n + 1)},
            drive_schedule=schedule,
            youtube_uploads={},
            state=state,
            output_base=tmp_path,
            config=MagicMock(),
            save_state=lambda s: saved.append(dict(s.youtube_uploads or {})),
            skip_youtube_upload=False,
            youtube_upload_enabled=True,
            clock=lambda: NOW,
        )
    return insert, book, saved


def test_an_upload_is_booked_only_after_youtube_shows_its_slot(tmp_path):
    yt = FakeYT(v1={"publish_at": None})  # the insert came back without the time
    _, book, _ = _run_loop(tmp_path, _schedule(SLOT), yt)
    assert yt.updates == [("v1", "private", SLOT)]
    rec = book.call_args.kwargs["record"]
    assert rec["publish_at"] == SLOT.isoformat() and rec["schedule_verified_at"]


def test_an_upload_youtube_rejected_stops_the_run_unbooked_but_saved(tmp_path):
    yt = FakeYT(v1={"publish_at": SLOT, "upload_status": "rejected"})
    state = make_state()
    with pytest.raises(LfScheduleUnverifiedError, match="video_id=v1"):
        _run_loop(tmp_path, _schedule(SLOT), yt, state=state)
    assert state.youtube_uploads[1]["video_id"] == "v1"  # a resume re-checks, never re-uploads


def test_an_unverified_upload_is_never_booked(tmp_path):
    yt = FakeYT()  # YouTube does not return v1
    book = MagicMock()
    with pytest.raises(LfScheduleUnverifiedError):
        _run_loop(tmp_path, _schedule(SLOT), yt, book=book)
    book.assert_not_called()


def test_an_lf_without_a_slot_is_never_inserted(tmp_path):
    yt = FakeYT(v1={"publish_at": SLOT})
    insert = MagicMock(
        side_effect=lambda **kw: {"video_id": "v1", "publish_at": kw["publish_at"].isoformat()}
    )
    with pytest.raises(RuntimeError, match=r"LF_NO_SLOT lf=2"):
        _run_loop(tmp_path, _schedule(SLOT), yt, n=2, insert=insert)
    assert [c.kwargs["lf"].index for c in insert.call_args_list] == [1]
