"""Free photo measures for a journal day: no model, no network.

Every number here is a plain measurement of the pixels or the EXIF, so the same
folder always ranks the same way. The near-duplicate rule matches the photo
sort's (``pipeline/photos/cull.py`` and ``sort_groups.py``): a 64-bit DCT pHash
within 5 bits at any time apart, or within 16 bits when both shots are at most
60 s apart. The values are repeated here, not imported, because importing
``gomoveshift.pipeline`` loads the whole video pipeline.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from PIL import Image, ImageOps

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic", ".webp"}
MEASURE_MAX_DIM = 1024  # measures run on a bounded downscale
NEAR_DUPLICATE_BITS = 5  # cull.NEAR_DUPLICATE_HAMMING_THRESHOLD
BURST_BITS = 16  # sort_groups.BURST_HAMMING_THRESHOLD
BURST_WINDOW_S = 60  # sort_groups.BURST_WINDOW_S
SHARPNESS_K = 120.0  # Laplacian variance at which sharpness reads 0.5
CLIP_LEVEL_BLACK, CLIP_LEVEL_WHITE = 8, 247

_EXIF_IFD, _GPS_IFD = 0x8769, 0x8825
_DATETIME_ORIGINAL, _DATETIME = 36867, 306
_MAKE, _MODEL = 271, 272


@dataclass
class Photo:
    path: Path
    width: int = 0
    height: int = 0
    taken: Optional[datetime] = None
    gps: Optional[tuple[float, float]] = None
    sharpness: float = 0.0  # 0..1
    exposure: float = 0.0  # 0..1, 1 = mid-grey mean and no clipping
    colour: float = 0.0  # 0..1 colourfulness
    phash: int = 0
    faces: int = 0  # OpenCV frontal-face detections (a hint, not proof)
    place: Optional[str] = None
    duplicate_of: Optional[str] = None
    used_in: Optional[str] = None  # where it already went (used_media ledger)
    gps_source: str = ""  # exif | google-photos-pin | none (``gps.resolve``)
    sha256: str = ""
    pick_rule: str = ""  # why it is, or is not, a candidate (``choose_candidates``)
    camera: str = ""  # EXIF Make and Model; "" when the file carries neither
    place_source: str = ""  # places.BY_NOTES | places.BY_GPS | places.GPS_FAR
    parts: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return self.path.name

    @property
    def portrait(self) -> bool:
        return self.height > self.width

    @property
    def score(self) -> float:
        """0..1. Sharpness counts most; a soft photo can't be saved by colour."""
        return round(self.sharpness * (0.5 + 0.25 * self.exposure + 0.25 * self.colour), 4)


def list_photos(folder: Path) -> list[Path]:
    return sorted(
        p for p in Path(folder).iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES
    )


def open_upright(path: Path) -> Image.Image:
    if path.suffix.lower() == ".heic":
        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
        except ImportError as exc:
            raise ValueError(f"{path.name}: HEIC needs pillow-heif") from exc
    im = Image.open(path)
    return ImageOps.exif_transpose(im).convert("RGB")


def _ratio(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return f if math.isfinite(f) else None


def _degrees(dms, ref) -> Optional[float]:
    try:
        d, m, s = (_ratio(x) for x in dms)
    except (TypeError, ValueError):
        return None
    if d is None or m is None or s is None:
        return None
    value = d + m / 60.0 + s / 3600.0
    if str(ref).strip().upper() in ("S", "W"):
        value = -value
    return value


_OFFSET_ORIGINAL = 36881  # EXIF OffsetTimeOriginal, e.g. "-04:00"


def read_capture_time(path: Path) -> Optional[datetime]:
    """The capture time, with its UTC offset when the camera wrote
    ``OffsetTimeOriginal`` (an aware datetime), else the camera's plain local
    time; None when unreadable."""
    taken, _ = read_exif(path)
    if taken is None:
        return None
    try:
        raw = Image.open(path).getexif().get_ifd(_EXIF_IFD).get(_OFFSET_ORIGINAL)
        offset = datetime.strptime(str(raw).strip(), "%z").tzinfo if raw else None
    except Exception:
        offset = None
    return taken.replace(tzinfo=offset) if offset else taken


def read_exif(path: Path) -> tuple[Optional[datetime], Optional[tuple[float, float]]]:
    try:
        exif = Image.open(path).getexif()
    except Exception:
        return None, None
    raw = exif.get_ifd(_EXIF_IFD).get(_DATETIME_ORIGINAL) or exif.get(_DATETIME)
    taken = None
    if isinstance(raw, str):
        try:
            taken = datetime.strptime(raw.strip()[:19], "%Y:%m:%d %H:%M:%S")
        except ValueError:
            taken = None
    gps = exif.get_ifd(_GPS_IFD)
    lat = _degrees(gps.get(2), gps.get(1)) if gps.get(2) else None
    lon = _degrees(gps.get(4), gps.get(3)) if gps.get(4) else None
    point = None
    if lat is not None and lon is not None and (lat, lon) != (0.0, 0.0):
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            point = (round(lat, 6), round(lon, 6))
    return taken, point


def read_camera(path: Path) -> str:
    """``"<Make> <Model>"`` from the EXIF, or "" when the file has neither (a copy a
    download or share re-encoded, which also drops the GPS)."""
    try:
        exif = Image.open(path).getexif()
    except Exception:
        return ""
    parts = []
    for tag in (_MAKE, _MODEL):
        value = exif.get(tag)
        if isinstance(value, bytes):
            value = value.decode("utf-8", "replace")
        value = str(value or "").strip().strip("\x00").strip()
        if value and value not in parts:
            parts.append(value)
    return " ".join(parts)


def not_original(photo: "Photo") -> bool:
    """No EXIF GPS and no camera make or model: the file is not the camera's
    original (a re-encoded or stripped download, a Drive share), whatever else it is."""
    return not photo.gps and not photo.camera


def _bounded(rgb: np.ndarray) -> np.ndarray:
    h, w = rgb.shape[:2]
    if max(h, w) > MEASURE_MAX_DIM:
        k = MEASURE_MAX_DIM / float(max(h, w))
        rgb = cv2.resize(
            rgb, (max(1, int(w * k)), max(1, int(h * k))), interpolation=cv2.INTER_AREA
        )
    return rgb


def phash(gray: np.ndarray) -> int:
    """64-bit DCT perceptual hash (same construction as ``cull._phash``)."""
    small = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    block = cv2.dct(small)[:8, :8].flatten()[1:]
    median = float(np.median(block))
    bits = 0
    for i, v in enumerate(block):
        if v > median:
            bits |= 1 << i
    return bits


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


_FACE_CASCADE = None


def _faces(gray: np.ndarray) -> int:
    global _FACE_CASCADE
    if _FACE_CASCADE is None:
        path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        _FACE_CASCADE = cv2.CascadeClassifier(str(path)) if path.exists() else False
    if not _FACE_CASCADE:
        return 0
    found = _FACE_CASCADE.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=8, minSize=(40, 40))
    return len(found)


def measure(path: Path) -> Photo:
    im = open_upright(path)
    photo = Photo(path=path, width=im.width, height=im.height)
    photo.taken, photo.gps = read_exif(path)
    photo.camera = read_camera(path)
    rgb = _bounded(np.asarray(im))
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    lap = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    photo.sharpness = round(lap / (lap + SHARPNESS_K), 4) if lap > 0 else 0.0
    black = float((gray <= CLIP_LEVEL_BLACK).mean())
    white = float((gray >= CLIP_LEVEL_WHITE).mean())
    mean = float(gray.mean()) / 255.0
    photo.exposure = round(max(0.0, 1.0 - 2.0 * abs(mean - 0.5) - 2.0 * (black + white)), 4)
    r, g, b = (rgb[..., i].astype(np.float32) for i in range(3))
    rg, yb = r - g, 0.5 * (r + g) - b
    colourfulness = math.hypot(rg.std(), yb.std()) + 0.3 * math.hypot(rg.mean(), yb.mean())
    photo.colour = round(
        min(colourfulness / 100.0, 1.0), 4
    )  # Hasler-Suesstrunk, ~100 = very colourful
    photo.phash = phash(gray)
    photo.faces = _faces(gray)
    photo.parts = dict(
        laplacian=round(lap, 1),
        mean=round(mean, 3),
        black=round(black, 4),
        white=round(white, 4),
        colourfulness=round(colourfulness, 1),
    )
    return photo


def mark_duplicates(photos: list[Photo]) -> None:
    """Keep the best-scoring shot of each look-alike group; mark the rest."""
    ranked = sorted(photos, key=lambda p: (-p.score, p.id))
    kept: list[Photo] = []
    for p in ranked:
        for k in kept:
            bits = hamming(p.phash, k.phash)
            close = (
                p.taken and k.taken and abs((p.taken - k.taken).total_seconds()) <= BURST_WINDOW_S
            )
            if bits <= NEAR_DUPLICATE_BITS or (close and bits <= BURST_BITS):
                p.duplicate_of = k.id
                break
        else:
            kept.append(p)


def choose_candidates(photos: list[Photo], limit: int = 16) -> list[Photo]:
    """The photos the AI step sees: no duplicates, every named place covered
    first by its best shot, then the best of the rest; returned in time order.
    A photo already used elsewhere (``used_in``) is never a candidate. Each photo
    in the pool gets the rule that put it in or left it out (``pick_rule``)."""
    pool = sorted(
        (p for p in photos if not p.duplicate_of and not p.used_in),
        key=lambda p: (-p.score, p.id),
    )
    chosen: list[Photo] = []
    seen_places: set[str] = set()
    for p in pool:
        if p.place and p.place not in seen_places and len(chosen) < limit:
            chosen.append(p)
            seen_places.add(p.place)
            p.pick_rule = f"best-scoring shot of {p.place}, a place the notes name"
    for rank, p in enumerate(pool, 1):
        if p in chosen:
            continue
        if len(chosen) < limit:
            chosen.append(p)
            p.pick_rule = f"next best by score (rank {rank} of {len(pool)})"
        else:
            p.pick_rule = (
                f"score rank {rank} of {len(pool)}: past the {limit}-photo candidate limit"
            )
    return sorted(chosen, key=lambda p: (p.taken or datetime.max, p.id))


def export_jpeg(path: Path, target: Path, max_dim: int, quality: int = 90) -> None:
    """Upright JPEG with no EXIF (so no GPS leaves with a published photo)."""
    im = open_upright(path)
    im.thumbnail((max_dim, max_dim), Image.LANCZOS)
    target.parent.mkdir(parents=True, exist_ok=True)
    im.save(target, "JPEG", quality=quality, optimize=True)
