"""Run the real long-form schedule read-back in a test that fakes YouTube with a MagicMock.

``conftest.pass_lf_schedule_readback`` lets the read-back pass through for upload
fixtures whose YouTube keeps no state. A test that needs the real one calls
``real_readback(monkeypatch, yt_mock, ...)``: the read-back is restored and the mock
answers ``video_upload_state`` from a state that ``update_privacy`` changes."""

from __future__ import annotations

from datetime import datetime, timezone


def real_readback(monkeypatch, yt_mock, *, privacy="private", publish_at=None):
    from gomoveshift.pipeline.drive_phases import external_systems_coordinator as esc
    from gomoveshift.pipeline.drive_phases import lf_schedule_guard as guard

    monkeypatch.setattr(
        esc, "_verify_lf_schedule", lambda yt, record, **kw: guard.verify_record(yt, record, **kw)
    )
    when = publish_at
    if isinstance(when, str):
        when = datetime.fromisoformat(when)
    live = {"privacy": privacy, "publish_at": when, "upload_status": "uploaded"}

    def _update(vid, *, privacy, publish_at=None):
        live["privacy"] = "private" if publish_at else privacy
        live["publish_at"] = (
            publish_at
            if publish_at is None or publish_at.tzinfo
            else publish_at.replace(tzinfo=timezone.utc)
        )

    yt_mock.video_upload_state.side_effect = lambda vid: dict(live)
    yt_mock.update_privacy.side_effect = _update
    return live
