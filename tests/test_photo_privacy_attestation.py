"""Stills record what a run could attest, mirroring the video attestation vocabulary
(day_master_encoder). Blur is off (owner decision, 2026-12-05): no detector runs, so every
required class is ``inconclusive`` with the reason, and never ``verified``."""

import pytest

from gomoveshift.pipeline.day_master_encoder import (
    PRIVACY_INCONCLUSIVE,
    PRIVACY_VERIFIED,
    REQUIRED_PRIVACY_CLASSES,
)
from gomoveshift.pipeline.photos import face_filter


@pytest.mark.parametrize("blur", [None, True, False])
def test_every_required_class_is_inconclusive_with_the_reason(blur):
    result = face_filter.attestable_privacy_classes(blur=blur)

    assert set(result) == set(REQUIRED_PRIVACY_CLASSES)
    for cls in REQUIRED_PRIVACY_CLASSES:
        assert result[cls]["state"] == PRIVACY_INCONCLUSIVE != PRIVACY_VERIFIED
        assert "blur disabled by owner 2026-12-05" in result[cls]["reason"]


def test_attestation_never_builds_or_resolves_a_detector():
    for name in (
        "_get_detectors",
        "resolve_face_model",
        "resolve_plate_model",
        "build_image_detectors",
    ):
        assert not hasattr(face_filter, name), name
    assert face_filter.blur_enabled() is False
