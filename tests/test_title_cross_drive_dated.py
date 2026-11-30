"""An exact title clash with a DIFFERENT drive's live video gets the drive date."""

from __future__ import annotations

import pytest

from gomoveshift.pipeline.exceptions import PhaseBCExitContractError
from gomoveshift.pipeline.title_builder import ensure_unique_titles

_TITLE = "County Cork, Ireland"
_LIVE = "county cork, ireland in 4k"
_IDS = {_LIVE: "VID1"}


def _run(**kw):
    base = dict(
        published_titles={_LIVE},
        published_title_ids=_IDS,
        drive_project="ireland-2025-09-19-old-head-courtmacsherry",
        lf_dates={1: "2025-09-19"},
        video_projects={"VID1": "ireland-2025-09-17-baltimore-clonakilty"},
    )
    base.update(kw)
    return ensure_unique_titles({1: _TITLE}, **base)


def test_cross_project_clash_gets_the_dated_title():
    assert _run() == {1: "County Cork, Ireland (Sep 19, 2025)"}


def test_same_project_clash_still_raises():
    with pytest.raises(PhaseBCExitContractError):
        _run(video_projects={"VID1": "ireland-2025-09-19-old-head-courtmacsherry"})


def test_unknown_project_still_raises():
    with pytest.raises(PhaseBCExitContractError):
        _run(video_projects={})


def test_unknown_drive_project_still_raises():
    with pytest.raises(PhaseBCExitContractError):
        _run(drive_project=None)


def test_no_measured_date_still_raises():
    with pytest.raises(PhaseBCExitContractError):
        _run(lf_dates={})


def test_dated_title_that_also_collides_raises():
    dated = "county cork, ireland (sep 19, 2025) in 4k"
    with pytest.raises(PhaseBCExitContractError):
        _run(published_titles={_LIVE, dated})


# 2026-11-27: Kerry-to-Cork's resumed Phase D refused "Ireland" as a duplicate of Early
# Clonakilty's live video every hour. A resume reloads ``per_lf_recording_date`` from
# pipeline_state.json, whose keys are strings ({"1": "2025-09-16"}), and the date lookup by the
# LF's int index found nothing. A fresh run (int keys) got the dated title.


def test_a_resumed_runs_string_keyed_lf_dates_still_give_the_dated_title():
    assert _run(lf_dates={"1": "2025-09-19"}) == {1: "County Cork, Ireland (Sep 19, 2025)"}


# 2026-11-30: the Early Clonakilty re-measure (``--skip-upload --no-youtube-upload``) stopped in
# Phase B/C because its title "Ireland" matched Early Clonakilty's own live long-form. With no
# YouTube upload this run, that video is not being duplicated: keep the title. An unrelated or
# unknown owner, or a run that does upload, still refuses.
_OWN = "ireland-2025-09-19-old-head-courtmacsherry"


def test_own_live_video_keeps_title_when_youtube_upload_is_off():
    assert _run(video_projects={"VID1": _OWN}, youtube_upload_off=True) == {1: _TITLE}


def test_own_live_video_still_raises_when_uploading():
    with pytest.raises(PhaseBCExitContractError):
        _run(video_projects={"VID1": _OWN}, youtube_upload_off=False)


def test_unknown_owner_still_raises_with_upload_off():
    with pytest.raises(PhaseBCExitContractError):
        _run(video_projects={}, youtube_upload_off=True)


def test_other_drive_clash_is_still_dated_with_upload_off():
    assert _run(youtube_upload_off=True) == {1: "County Cork, Ireland (Sep 19, 2025)"}


@pytest.mark.parametrize(
    ("flags", "off"),
    [
        ({"youtube_upload": True}, False),
        ({"youtube_upload": False}, True),
        ({"youtube_upload": True, "skip_upload": True}, True),
        ({"youtube_upload": True, "skip_youtube_upload": True}, True),
    ],
)
def test_youtube_upload_off_matches_the_phase_d_gate(flags, off):
    from types import SimpleNamespace

    from gomoveshift.pipeline.upload_intent import youtube_upload_off

    base = {"youtube_upload": False, "skip_upload": False, "skip_youtube_upload": False}
    assert youtube_upload_off(SimpleNamespace(**{**base, **flags})) is off
