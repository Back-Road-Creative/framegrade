"""Tests for face_filter -- blur is off (owner decision, 2026-12-05): photos publish as
developed, the source photo is never modified, only an unreadable photo is withheld, and
selector integration keeps working."""

import json
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from gomoveshift.pipeline.photos import face_filter
from gomoveshift.pipeline.photos.face_filter import should_withhold_photo
from gomoveshift.pipeline.photos.resizer import PhotoResizer

PATCH = (60, 40, 50, 50)  # x, y, w, h of the synthetic "face"


def _make_solid_image(tmp_path: Path, name: str = "landscape.jpg", size=(200, 300)) -> Path:
    """Create a solid-color test image (no faces)."""
    img = np.zeros((size[0], size[1], 3), dtype=np.uint8)
    img[:] = (120, 180, 80)  # Green-ish landscape color
    path = tmp_path / name
    cv2.imwrite(str(path), img)
    return path


def _face_photo(tmp_path, name="photo.png"):
    """Photo with a STRIPED bright patch -- stripes so a real blur would change pixels."""
    img = np.full((200, 200, 3), 90, dtype=np.uint8)
    x, y, w, h = PATCH
    img[y : y + h, x : x + w], img[y : y + h : 2, x : x + w] = 255, 205
    cv2.imwrite(str(path := tmp_path / name), img)
    return path


def _patch_std(path: Path) -> float:
    """Stripe contrast in the CORE of the patch -- collapses towards 0 once blurred."""
    x, y, w, h = PATCH
    core = cv2.imread(str(path))[y + h // 3 : y + 2 * h // 3, x + w // 3 : x + 2 * w // 3]
    return float(core.std())


def _resize(tmp_path, src: Path):
    out = PhotoResizer(target_width=1080, output_base=tmp_path / "resized").resize_batch(
        [str(src)], "2026-08-01"
    )
    return out[0]


def test_source_photo_is_never_modified(tmp_path):
    """REGRESSION GUARD: the source photo in the site checkout must come out of a run
    byte-for-byte identical."""
    src = _face_photo(tmp_path)
    before = src.read_bytes()

    _resize(tmp_path, src)

    assert src.read_bytes() == before


def test_resized_output_is_not_blurred(tmp_path):
    """Blur is off: the uploaded artifact keeps the patch's detail, whatever is in it."""
    src = _face_photo(tmp_path)

    out = _resize(tmp_path, src)

    assert _patch_std(out) > _patch_std(src) / 2


def test_there_is_no_detector_to_resolve():
    """Nothing in the still path builds, resolves or runs a detector any more."""
    for name in ("_get_detectors", "_detect_regions", "_blur_enabled"):
        assert not hasattr(face_filter, name), name


def test_the_publish_copy_is_the_frame_as_it_is():
    """Blur is off: the still the callers publish is the frame they passed in."""
    import numpy as np

    rgb = np.zeros((4, 4, 3), dtype=np.uint8)
    out, regions = face_filter.blur_faces_for_publish(rgb, "a.jpg", blur=True)
    assert out is rgb and regions == 0


class TestShouldWithholdPhoto:
    """Contract of the selection gate: True means WITHHOLD (an unreadable photo only)."""

    def test_face_is_no_reason_to_withhold(self, tmp_path):
        path = _face_photo(tmp_path)
        before = path.read_bytes()

        assert should_withhold_photo(str(path)) is False
        assert should_withhold_photo(str(path), blur=False) is False
        assert path.read_bytes() == before

    def test_no_faces_in_landscape(self, tmp_path):
        """Solid-color image should have no detected faces."""
        img_path = _make_solid_image(tmp_path)
        assert should_withhold_photo(str(img_path)) is False

    def test_missing_file(self, tmp_path):
        """Missing file should return False with warning."""
        result = should_withhold_photo(str(tmp_path / "does_not_exist.jpg"))
        assert result is False

    def test_unreadable_image(self, tmp_path):
        """A corrupt/unreadable file cannot be published, so it is WITHHELD."""
        bad_file = tmp_path / "corrupt.jpg"
        bad_file.write_bytes(b"not an image")
        assert should_withhold_photo(str(bad_file)) is True


class TestSelectorFaceFiltering:
    """Integration tests for face filtering in PhotoSelector."""

    def _make_journey_fixtures(self, tmp_path):
        """Create minimal journey fixtures for selector testing."""
        site_root = tmp_path / "site"
        content_dir = site_root / "content" / "journeys"
        content_dir.mkdir(parents=True)
        images_dir = site_root / "static" / "images" / "journeys" / "test-journey"
        images_dir.mkdir(parents=True)

        # Create journey markdown with frontmatter
        md_content = """---
title: Test Journey
days:
  - day_number: 1
    date: "2024-01-01"
    summary: "Day one"
    locations: ["Place A"]
    photos:
      - location: "Place A"
        photos:
          - "photo-001.jpg"
          - "photo-002.jpg"
          - "photo-003.jpg"
---
Content here.
"""
        (content_dir / "test-journey.md").write_text(md_content)

        # Create actual image files
        for i, name in enumerate(["photo-001.jpg", "photo-002.jpg", "photo-003.jpg"]):
            # Sharp, distinct frames: a flat black frame would be cull-skipped.
            img = np.random.default_rng(i).integers(0, 256, (100, 100, 3), dtype=np.uint8)
            cv2.imwrite(str(images_dir / name), img)

        return site_root

    def test_selector_filter_faces_skips(self, tmp_path):
        """Photos with faces should be skipped during selection."""
        from gomoveshift.pipeline.photos.selector import PhotoSelector

        site_root = self._make_journey_fixtures(tmp_path)
        state_path = tmp_path / "state.json"

        selector = PhotoSelector(site_root=site_root, state_path=state_path)

        # Mock the gate: photo-002 is withheld, others are not
        def mock_withhold(path, **kwargs):
            return "photo-002" in path

        with patch("gomoveshift.pipeline.photos.selector._should_withhold", mock_withhold):
            with patch("gomoveshift.pipeline.photos.selector._FACE_FILTER_AVAILABLE", True):
                # count=2: photo-002 is filtered out, so 001 + 003 fill the batch
                selections = selector.select_batch(count=2, filter_faces=True)

        filenames = [s.filename for s in selections]
        assert "photo-002.jpg" not in filenames
        assert "photo-001.jpg" in filenames
        assert "photo-003.jpg" in filenames

    def test_selector_face_skip_not_persisted(self, tmp_path):
        """Face-skipped photos should NOT be saved as 'posted' in state."""
        from gomoveshift.pipeline.photos.selector import PhotoSelector

        site_root = self._make_journey_fixtures(tmp_path)
        state_path = tmp_path / "state.json"

        selector = PhotoSelector(site_root=site_root, state_path=state_path)

        # Mock: photo-002 is withheld
        def mock_withhold(path, **kwargs):
            return "photo-002" in path

        with patch("gomoveshift.pipeline.photos.selector._should_withhold", mock_withhold):
            with patch("gomoveshift.pipeline.photos.selector._FACE_FILTER_AVAILABLE", True):
                selector.select_batch(count=2, filter_faces=True)

        # Read persisted state
        state_data = json.loads(state_path.read_text())
        posted = state_data["posted_photos"]

        # photo-002 was face-skipped — it should NOT appear in posted_photos
        assert "test-journey/photo-002.jpg" not in posted
        # photo-001 and photo-003 were actually selected — they should be posted
        assert "test-journey/photo-001.jpg" in posted
        assert "test-journey/photo-003.jpg" in posted
