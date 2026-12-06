"""Still-photo privacy: blur is OFF (owner decision, 2026-12-05).

Photos are published as developed. Nothing here detects, masks or blurs; the
owner turned privacy blur off for every video and photo after it masked grass,
cattle, sheep and part of a cottage and never a person. What stays:

* ``attestable_privacy_classes`` reports every required class ``inconclusive``
  with the reason, so a record never claims a detector ran;
* ``should_withhold_photo`` withholds only a photo that cannot be read;
* ``FACE_CONF`` is the stills face threshold ``clip_faces`` still reads.
"""

import logging
from pathlib import Path
from typing import Optional

import cv2

from ..day_master_encoder import (
    PRIVACY_INCONCLUSIVE,
    REQUIRED_PRIVACY_CLASSES,
)

logger = logging.getLogger(__name__)

FACE_CONF = 0.4  # stills are cleaner than moving 4K, so the video threshold carries over


class FaceBlurError(RuntimeError):
    """Kept for callers that catch it; nothing raises it now that blur is off."""


def blur_enabled() -> bool:
    """Always False: blur disabled by owner 2026-12-05."""
    return False


BLUR_DISABLED_REASON = (
    "blur disabled by owner 2026-12-05; nothing is detected or blurred, so nothing is attested"
)


def attestable_privacy_classes(blur: Optional[bool] = None) -> dict:
    """The four required privacy classes (``REQUIRED_PRIVACY_CLASSES``), each
    ``inconclusive`` with the reason ``BLUR_DISABLED_REASON``.

    Blur is disabled by owner decision (2026-12-05): no detector runs, so no
    class can honestly be ``verified``. The publish gate no longer reads these
    states (``dispatch.privacy_hold_reason``), but the record keeps saying so
    rather than claiming a pass. ``blur`` is ignored and kept so callers need
    not change; there is no way to switch blur back on.
    """
    del blur
    return {
        cls: {"state": PRIVACY_INCONCLUSIVE, "reason": BLUR_DISABLED_REASON}
        for cls in REQUIRED_PRIVACY_CLASSES
    }


def blur_faces_for_publish(rgb, label: str, blur: Optional[bool] = None):
    """(frame, 0): blur is off (owner, 2026-12-05), so the frame goes out as it is.

    Kept only for the night-private export and route-story callers until they stop
    calling it; nothing is detected and nothing is blurred."""
    del label, blur
    return rgb, 0


def should_withhold_photo(photo_path: str, blur: Optional[bool] = None) -> bool:
    """Selection gate: True means WITHHOLD this photo from the batch.

    Blur is disabled by owner decision (2026-12-05), so a privacy region is no
    reason to withhold; only an unreadable photo is withheld. Nothing is detected
    and nothing is written to disk. A missing file needs no gate (False).
    """
    del blur
    path = Path(photo_path)
    if not path.exists():
        logger.warning(f"Photo not found for face check: {photo_path}")
        return False

    img = cv2.imread(str(path))
    if img is None:  # unreadable, so unpublishable
        logger.warning(f"Could not read image, withholding: {photo_path}")
        return True
    return False
