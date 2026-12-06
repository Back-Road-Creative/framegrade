"""Every still the film composites or exports is blurred + EXIF-stripped
into a working copy BEFORE it is used -- the film never reads an original
photo path past the gate. See ``docs/pipeline/125-route-story-privacy-gate.md``.
"""

from pathlib import Path

import numpy as np
from PIL import Image

from gomoveshift.pipeline.route_story.anchors import MediaAnchor
from gomoveshift.pipeline.route_story.film import PhotoMoment
from gomoveshift.pipeline.route_story.privacy import apply_privacy_gate
from gomoveshift.publishing.dispatch import PRIVACY_REQUIRED_CLASSES, privacy_hold_reason

PATCH = (10, 10, 20, 20)
GPS_IFD_TAG = 0x8825


def _gps_exif() -> Image.Exif:
    """A minimal GPS EXIF block, mirroring ``tests/test_photo_resizer.py``'s
    own fixture -- no piexif dependency needed."""
    exif = Image.Exif()
    exif[GPS_IFD_TAG] = {1: "N", 2: (41.0, 0.0, 0.0), 3: "W", 4: (71.0, 0.0, 0.0)}
    return exif


def _photo_with_gps(tmp_path: Path, name: str = "a.jpg") -> PhotoMoment:
    """A real JPEG carrying GPS EXIF, so the gate's strip is a real assertion."""
    path = tmp_path / name
    Image.fromarray(np.full((60, 60, 3), 90, dtype=np.uint8)).save(path, "JPEG", exif=_gps_exif())

    anchor = MediaAnchor(name, "mapped", 12.0, 41.0, -71.0)
    return PhotoMoment(path, anchor, captured_at_exif_s=12.0)


def test_every_run_records_every_class_inconclusive_and_never_holds(tmp_path):
    """Blur is off (owner decision, 2026-12-05): ``blur`` is ignored, every class is recorded
    ``inconclusive``, and the publisher hold gate reads no hold."""
    photo = _photo_with_gps(tmp_path)

    for blur in (None, True, False):
        result = apply_privacy_gate([photo], blur=blur, work_dir=tmp_path / f"work-{blur}")

        assert set(result.attestation["classes"]) == set(PRIVACY_REQUIRED_CLASSES)
        for cls in PRIVACY_REQUIRED_CLASSES:
            assert result.attestation["classes"][cls]["state"] == "inconclusive"
        assert privacy_hold_reason(result.attestation) is None


def test_working_copy_has_no_gps_while_source_still_does(tmp_path):

    photo = _photo_with_gps(tmp_path)
    result = apply_privacy_gate([photo], blur=None, work_dir=tmp_path / "work")

    gated_path = Path(result.photos[0].source)
    assert gated_path != Path(photo.source)
    with Image.open(photo.source) as src_img:
        assert GPS_IFD_TAG in src_img.getexif()  # source untouched, still carries GPS

    with Image.open(gated_path) as out_img:
        assert GPS_IFD_TAG not in out_img.getexif()


def test_gated_photo_path_is_under_work_dir_never_the_original(tmp_path):
    """The film must composite the WORKING copy -- never re-read the
    caller's original photo path."""
    work_dir = tmp_path / "work"

    photo = _photo_with_gps(tmp_path)
    result = apply_privacy_gate([photo], blur=None, work_dir=work_dir)

    gated_path = Path(result.photos[0].source)
    assert work_dir in gated_path.parents
    assert not gated_path.samefile(photo.source)


def test_the_working_copy_is_the_photo_as_shot(tmp_path):
    """No detector runs, so the pixels are unchanged (EXIF aside)."""
    photo = _photo_with_gps(tmp_path)
    result = apply_privacy_gate([photo], blur=None, work_dir=tmp_path / "work")

    with Image.open(photo.source) as src, Image.open(result.photos[0].source) as out:
        assert np.abs(np.asarray(src, dtype=int) - np.asarray(out, dtype=int)).max() <= 2
