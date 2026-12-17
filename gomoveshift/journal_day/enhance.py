"""Enhance a journal day's photos before any of them is scored or picked.

Every photo in the day's folder is developed once, and that one developed file is
what the day uses from then on: ``photos.measure`` scores its pixels (sharpness,
exposure, colour, look-alikes, faces), the website and Instagram picks are exported
from it, and the photo reel's stills are planned from it without a second grade.
The original keeps everything that is not pixels: its EXIF capture time, GPS and
camera, its sha256 for the used-media ledger and the picks record, and its name.

The method sits behind one function, :data:`ENHANCER`, so another can be swapped in
without touching the plumbing. It is called with the original's path and returns
``(identity, render)``: ``identity`` names everything that decides the pixels (it
keys the cache), ``render()`` returns them as an upright uint8 sRGB array. The
shipped method is :func:`develop_enhancer`: the photo pipeline's measured develop
(``pipeline/photos/develop.py``: decode, denoise only where noise is measured,
the grade engine in photo mode for exposure, contrast, white balance and colour,
sharpen last on the graded frame). It is deterministic and adds no detail that is
not in the photo; no model runs.

Developed files are cached in ``<out>/enhanced/`` under a key made of the
original's content (sha256) and the method's identity, so a re-run of the day
develops nothing it has developed before, and any change to the photo or to the
develop code develops it again. A photo that cannot be developed is an error that
names it: the day never falls back to the raw photo.

Licence plates are blurred in the enhanced file, before anything reads it, so no post
photo, Instagram crop or reel still can show one: the video pipeline's YOLO plate
model (SHA-checked) finds them, and only plates; no face, person or vehicle detector
runs (the owner turned those off, 2026-12-05). How many were blurred is kept beside
the file (``<name>.plates``, only when there were any) for the day's warnings. No plate model, no enhanced file:
the photo is an error, never published unblurred.
"""

from __future__ import annotations

import functools
import hashlib
import os
from pathlib import Path
from typing import Callable

import numpy as np

ENHANCED_DIR = "enhanced"
#: Changes when this module's own file layout changes (not the develop code: its
#: identity is already in every key).
ENHANCE_SCHEMA = "2"  # 2: licence plates blurred
ENHANCED_SUFFIX = ".jpg"
PLATES_SUFFIX = ".plates"
#: plate detector settings: the video blur's own (``redactcam.detect_image`` defaults)
PLATE_CONF, PLATE_TILE_PX, PLATE_MAX_AREA_FRAC = 0.4, 1280, 0.01

Render = Callable[[], np.ndarray]


class EnhanceError(RuntimeError):
    """A photo could not be enhanced. Always names the photo."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _decode(path: Path):
    """``develop.decode``, plus a WebP (a journal day takes one; the photo pipeline's
    decoder list does not) through the same Pillow path: upright, ICC to sRGB."""
    from ..pipeline.photos import develop as dv

    if path.suffix.lower() in dv.SUPPORTED_EXTENSIONS:
        return dv.decode(path)
    try:
        rgb, depth, width, height, decoder, is_raw = dv._decode_pil(path)
    except Exception as exc:
        raise dv.PhotoDecodeError(f"{path}: could not decode this file: {exc}") from exc
    return dv.DecodedPhoto(rgb, path, decoder, width, height, depth, is_raw)


def develop_enhancer(path: Path) -> tuple[str, Render]:
    """The measured develop (``develop.develop`` with its defaults, so exactly what a
    plain ``photos develop`` of this file grades), keyed on ``develop_cache_key``."""
    from ..pipeline.color_correction import GRADE_MODE_PHOTO, compute_correction
    from ..pipeline.photos import develop as dv

    decoded = _decode(path)
    # What ``develop`` measures itself when it is given no params, measured here so
    # the key can carry them (the cache contract keys on the params).
    params = compute_correction(dv._frame_stats(decoded.rgb), mode=GRADE_MODE_PHOTO)
    key = dv.develop_cache_key(path, params, decoded.decoder, options=dv.DevelopOptions(), depth=8)
    return f"develop:{key}", lambda: dv.develop(decoded, params).rgb


#: The one function that enhances a photo (see the module docstring).
ENHANCER: Callable[[Path], tuple[str, Render]] = develop_enhancer


def cache_name(original: Path, content_sha256: str, identity: str) -> str:
    """``<stem>.<key>.jpg``: the stem so a message names the photo, the key from the
    original's content and the method's identity."""
    key = hashlib.sha256(f"{ENHANCE_SCHEMA}|{content_sha256}|{identity}".encode()).hexdigest()
    return f"{original.stem}.{key[:20]}{ENHANCED_SUFFIX}"


def _write(rgb: np.ndarray, target: Path) -> None:
    """A gallery master: sRGB-tagged, full-chroma JPEG at the gallery quality, built
    from a bare array (so no EXIF, no GPS), written atomically."""
    from ..pipeline.photos.develop import export_jpeg

    rgb = np.asarray(rgb)
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError(f"enhanced pixels are not HxWx3 RGB (shape {rgb.shape})")
    if rgb.dtype != np.uint8:
        peak = float(np.iinfo(rgb.dtype).max) if np.issubdtype(rgb.dtype, np.integer) else 1.0
        rgb = np.clip(np.rint(rgb.astype(np.float64) * (255.0 / peak)), 0, 255).astype(np.uint8)
    export_jpeg(rgb, target)


@functools.cache
def plate_detector():
    """The licence-plate detector, built once, or ``None`` when the model can't be had."""
    from redactcam.detect import build_image_detectors

    from ..analysis import resolve_plate_model
    from ..config import DriveConfig

    model = resolve_plate_model(DriveConfig())
    return None if model is None else build_image_detectors(plate_model_path=model)[1]


def plate_boxes(rgb: np.ndarray, detector) -> list[tuple[int, int, int, int]]:
    """``(x, y, w, h)`` of each licence plate in an upright RGB frame."""
    import cv2
    from redactcam.detect import detect_plates, frame_tiles

    frame = cv2.cvtColor(np.ascontiguousarray(rgb), cv2.COLOR_RGB2BGR)
    tiles = frame_tiles(frame.shape[1], frame.shape[0], PLATE_TILE_PX, 0.15)
    found = detect_plates(frame, detector, PLATE_CONF, tiles, PLATE_MAX_AREA_FRAC)
    return [tuple(int(v) for v in b) for b in found]


def blur_boxes(rgb: np.ndarray, boxes) -> np.ndarray:
    """``rgb`` with each ``(x, y, w, h)`` box, padded a quarter each way, blurred past reading."""
    from PIL import Image, ImageFilter

    im = Image.fromarray(np.asarray(rgb))
    for x, y, w, h in boxes:
        px, py = w // 4 + 2, h // 4 + 2
        area = (
            max(0, x - px),
            max(0, y - py),
            min(im.width, x + w + px),
            min(im.height, y + h + py),
        )
        region = im.crop(area)
        im.paste(region.filter(ImageFilter.GaussianBlur(max(region.size) / 6)), area[:2])
    return np.asarray(im)


def plates_blurred(enhanced: Path) -> int:
    """How many licence plates :func:`enhance` blurred in this enhanced file."""
    side = Path(f"{enhanced}{PLATES_SUFFIX}")
    return int(side.read_text().strip() or 0) if side.is_file() else 0


def enhance(path: Path, cache_dir: Path, enhancer: Callable | None = None) -> Path:
    """The enhanced file for the photo at ``path``, developed now or found in
    ``cache_dir``. Raises :class:`EnhanceError` naming the photo when it can't be."""
    path = Path(path)
    enhancer = enhancer or ENHANCER
    try:
        identity, render = enhancer(path)
        target = Path(cache_dir) / cache_name(path, _sha256(path), identity)
        if not target.is_file():
            detector = plate_detector()
            if detector is None:
                raise RuntimeError("the licence-plate model could not be loaded")
            rgb = render()
            boxes = plate_boxes(rgb, detector)
            _write(blur_boxes(rgb, boxes) if boxes else rgb, target)
            if boxes:
                Path(f"{target}{PLATES_SUFFIX}").write_text(str(len(boxes)))
    except Exception as exc:
        raise EnhanceError(f"{path.name}: could not be enhanced: {exc}") from exc
    return target


def prune(cache_dir: Path, keep) -> int:
    """Remove the enhanced files in ``cache_dir`` this run did not use (an older
    develop, or a photo no longer in the folder). Returns how many went."""
    keep = {Path(p).name for p in keep}
    keep |= {f"{name}{PLATES_SUFFIX}" for name in keep}
    gone = 0
    cache_dir = Path(cache_dir)
    if not cache_dir.is_dir():
        return 0
    for entry in cache_dir.iterdir():
        if entry.is_file() and entry.name not in keep:
            try:
                os.unlink(entry)
                gone += 1
            except OSError:
                pass
    return gone
