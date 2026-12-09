"""
GoMoveShift Video Processing Pipeline

Automated driving video processing with:
- Road sign detection and OCR
- Dead spot (stopped vehicle) detection
- Intelligent segmentation at location boundaries
- Web UI for review and approval
"""

__version__ = "0.3.269"

# Phone cameras now shoot 200-megapixel photos (16320 x 12240 = 199.8 MP).
# Pillow's default bomb guard (89.5 MP, hard error above twice that) refused
# them, so 26 of Joe's Ireland originals could not be opened for photo picks or
# the used-photo ledger (2026-11-30). Every image here is Joe's own file, so
# the limit is raised once for the whole package; anything past twice this
# (420 MP) is still refused.
PHONE_CAMERA_MAX_PIXELS = 210_000_000


def _allow_phone_camera_photos() -> None:
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover - Pillow is a required dependency
        return
    current = Image.MAX_IMAGE_PIXELS
    if current is not None and current < PHONE_CAMERA_MAX_PIXELS:
        Image.MAX_IMAGE_PIXELS = PHONE_CAMERA_MAX_PIXELS


_allow_phone_camera_photos()
