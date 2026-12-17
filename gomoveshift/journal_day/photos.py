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
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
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
# Hand-held look-alikes (same scene, a few steps or a slight turn apart) are 18-30 pHash
# bits apart, no closer than unrelated shots, so ``mark_duplicates`` also compares two
# shots by structure; only photos at most this far apart in time are compared.
LOOKALIKE_WINDOW_S = 900
LOOKALIKE_WIDTH = 800  # the structure comparison runs on this long side
LOOKALIKE_INLIERS = 25  # RANSAC-verified ORB matches: same view, turned or shifted
LOOKALIKE_EDGE_COS = 0.95  # edge-orientation layout (8x6 cells x 4 angles), cosine
LOOKALIKE_LAYOUT_CORR = 0.88  # 16x12 Lab layout correlation; both must hold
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
    gps_source: str = ""  # gpx-track | voice-note (``track``) | exif | google-photos-pin | none
    sha256: str = ""
    pick_rule: str = ""  # why it is, or is not, a candidate (``choose_candidates``)
    camera: str = ""  # EXIF Make and Model; "" when the file carries neither
    place_source: str = ""  # places.BY_GPS | places.GPS_FAR | places.BY_COUNTY
    offset: Optional[timedelta] = None  # EXIF OffsetTimeOriginal, when the camera wrote it
    time_source: str = ""  # TIME_EXIF | TIME_NAME | TIME_MTIME | TIME_INPUT (``capture_order``)
    # True when ``taken`` came from the file name (``time_from_name``), not the EXIF.
    taken_from_name: bool = False
    order: int = -1  # 0-based place in capture order (``capture_order``); -1 unset
    parts: dict = field(default_factory=dict)
    # The enhanced file (``enhance.enhance``) its scores were measured on, and the file
    # every published copy and reel still is made from; None when measured raw.
    enhanced: Optional[Path] = None
    # The enhanced file's own pHash; ``phash`` is always the original's, so the
    # used-media ledger never drifts with the enhance (``used_media.mark_used``).
    enhanced_phash: Optional[int] = None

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


def read_offset(path: Path) -> Optional[timedelta]:
    """EXIF ``OffsetTimeOriginal`` (``"-04:00"``) as a UTC offset; None when absent."""
    try:
        raw = Image.open(path).getexif().get_ifd(_EXIF_IFD).get(_OFFSET_ORIGINAL)
        zone = datetime.strptime(str(raw).strip(), "%z").tzinfo if raw else None
    except Exception:
        return None
    return zone.utcoffset(None) if zone else None


_NAME_TIME = re.compile(r"(20[0-9]{6})_([0-9]{6})(?:~[0-9]{1,2})?(?:\.[A-Za-z0-9]+)$")


def time_from_name(path: Path) -> Optional[datetime]:
    """The phone's capture time from a file name it gave (``YYYYMMDD_HHMMSS.jpg``, an
    edit ``YYYYMMDD_HHMMSS~2.jpg``): the camera's plain local time; None for any
    other name or an impossible date."""
    found = _NAME_TIME.fullmatch(Path(path).name)
    if not found:
        return None
    try:
        return datetime.strptime(found[1] + found[2], "%Y%m%d%H%M%S")
    except ValueError:
        return None


def read_capture_time(path: Path) -> Optional[datetime]:
    """The capture time, with its UTC offset when the camera wrote
    ``OffsetTimeOriginal`` (an aware datetime), else the camera's plain local
    time, else the phone's file name's time (:func:`time_from_name`); None when
    none of them is there."""
    taken, _ = read_exif(path)
    if taken is None:
        return time_from_name(path)
    offset = read_offset(path)
    return taken.replace(tzinfo=timezone(offset)) if offset is not None else taken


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


def measure(path: Path, enhanced: Optional[Path] = None) -> Photo:
    """Score a photo. The EXIF (time, GPS, camera) is always the original's at
    ``path``; the pixels are ``enhanced``'s when given (``enhance.enhance``). The
    pHash is always the original's (``phash``), as every used-media row made before
    photos were enhanced holds it; the enhanced file's is ``enhanced_phash``."""
    im = open_upright(enhanced or path)
    photo = Photo(path=path, width=im.width, height=im.height, enhanced=enhanced)
    photo.taken, photo.gps = read_exif(path)
    photo.offset = read_offset(path) if photo.taken else None
    if photo.taken is None and (named := time_from_name(path)) is not None:
        photo.taken, photo.taken_from_name = named, True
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
    if enhanced is not None:
        photo.enhanced_phash = photo.phash
        original = _bounded(np.asarray(open_upright(path)))
        photo.phash = phash(cv2.cvtColor(original, cv2.COLOR_RGB2GRAY))
    photo.faces = _faces(gray)
    photo.parts = dict(
        laplacian=round(lap, 1),
        mean=round(mean, 3),
        black=round(black, 4),
        white=round(white, 4),
        colourfulness=round(colourfulness, 1),
    )
    return photo


@dataclass
class _Look:
    """What ``look_alike`` compares: ORB keypoints plus two coarse layouts."""

    points: np.ndarray
    descriptors: Optional[np.ndarray]
    edges: np.ndarray  # unit vector, sqrt of oriented edge energy per grid cell
    lab: np.ndarray  # zero-mean, unit-norm 16x12 Lab thumbnail


def _unit(v: np.ndarray) -> np.ndarray:
    v = v.astype(np.float32).ravel()
    v = v - v.mean() if v.size else v
    n = float(np.linalg.norm(v))
    return v / n if n else v


def _look(path: Path) -> Optional[_Look]:
    try:
        rgb = np.asarray(open_upright(path).convert("RGB"))
    except Exception:  # noqa: BLE001 -- an unreadable file is simply never a look-alike
        return None
    h, w = rgb.shape[:2]
    k = LOOKALIKE_WIDTH / float(max(h, w))
    if k < 1:
        rgb = cv2.resize(
            rgb, (max(1, int(w * k)), max(1, int(h * k))), interpolation=cv2.INTER_AREA
        )
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    keypoints, descriptors = cv2.ORB_create(nfeatures=2000).detectAndCompute(gray, None)
    points = np.float32([kp.pt for kp in keypoints]).reshape(-1, 2)
    small = cv2.resize(gray, (256, 192), interpolation=cv2.INTER_AREA).astype(np.float32)
    gx, gy = cv2.Sobel(small, cv2.CV_32F, 1, 0), cv2.Sobel(small, cv2.CV_32F, 0, 1)
    mag = np.hypot(gx, gy)
    angle = np.minimum(((np.arctan2(gy, gx) % np.pi) / np.pi * 4).astype(int), 3)
    cells = []
    for r in range(6):
        for c in range(8):
            rows, cols = slice(r * 32, (r + 1) * 32), slice(c * 32, (c + 1) * 32)
            m, a = mag[rows, cols], angle[rows, cols]
            cells.extend(float(m[a == o].sum()) for o in range(4))
    edges = np.sqrt(np.asarray(cells, np.float32))
    edges = edges / (float(np.linalg.norm(edges)) or 1.0)
    lab = cv2.resize(cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB), (16, 12), interpolation=cv2.INTER_AREA)
    return _Look(points, descriptors, edges, _unit(lab))


def _orb_inliers(a: _Look, b: _Look) -> int:
    if a.descriptors is None or b.descriptors is None or min(len(a.points), len(b.points)) < 20:
        return 0
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(a.descriptors, b.descriptors, k=2)
    good = [m[0] for m in pairs if len(m) == 2 and m[0].distance < 0.75 * m[1].distance]
    if len(good) < LOOKALIKE_INLIERS:
        return 0
    src = a.points[[m.queryIdx for m in good]].reshape(-1, 1, 2)
    dst = b.points[[m.trainIdx for m in good]].reshape(-1, 1, 2)
    _, mask = cv2.findHomography(src, dst, cv2.RANSAC, 5.0)
    return int(mask.sum()) if mask is not None else 0


def look_alike(a: _Look, b: _Look) -> bool:
    """Same scene from a slightly different spot: the frames line up under a
    homography (turned or shifted shot), or share their edge layout and colour layout
    (a few steps on, where little lines up but the picture reads the same)."""
    if (
        float(a.edges @ b.edges) >= LOOKALIKE_EDGE_COS
        and float(a.lab @ b.lab) >= LOOKALIKE_LAYOUT_CORR
    ):
        return True
    return _orb_inliers(a, b) >= LOOKALIKE_INLIERS


def mark_duplicates(photos: list[Photo]) -> None:
    """Keep the best-scoring shot of each look-alike group; mark the rest."""
    ranked = sorted(photos, key=lambda p: (-p.score, p.id))
    kept: list[Photo] = []
    looks: dict[str, Optional[_Look]] = {}

    def look_of(photo: Photo) -> Optional[_Look]:
        if photo.id not in looks:
            looks[photo.id] = _look(photo.path)
        return looks[photo.id]

    for p in ranked:
        for k in kept:
            bits = hamming(p.phash, k.phash)
            gap = abs((p.taken - k.taken).total_seconds()) if p.taken and k.taken else None
            close = gap is not None and gap <= BURST_WINDOW_S
            same = bits <= NEAR_DUPLICATE_BITS or (close and bits <= BURST_BITS)
            if not same and (gap is None or gap <= LOOKALIKE_WINDOW_S):
                a, b = look_of(p), look_of(k)
                same = a is not None and b is not None and look_alike(a, b)
            if same:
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
    return in_capture_order(chosen)


KEEP_ALL_RULE = "every edited photo of the day (--keep-all-photos)"


def keep_every_photo(photos: list[Photo], limit: int) -> list[Photo]:
    """``--keep-all-photos``: every photo of the day is a candidate, look-alikes
    included (``mark_duplicates`` is not run); only one already used elsewhere
    (``used_in``) is never one. Past ``limit`` the best-scoring ``limit`` stay and the
    rest are left out, each with the rule that says so (``pick_rule``). Returned in
    capture order."""
    pool = sorted((p for p in photos if not p.used_in), key=lambda p: (-p.score, p.id))
    for rank, p in enumerate(pool, 1):
        p.pick_rule = (
            KEEP_ALL_RULE
            if rank <= limit
            else f"score rank {rank} of {len(pool)}: the website takes at most {limit} photos"
        )
    return in_capture_order(pool[:limit])


TIME_EXIF = "exif"  # DateTimeOriginal, with OffsetTimeOriginal where the camera wrote it
TIME_NAME = "file name"  # the phone's YYYYMMDD_HHMMSS name, when the EXIF has no time
TIME_MTIME = "file mtime"
TIME_INPUT = "input order"


def capture_order(photos: list[Photo]) -> list[str]:
    """Number the photos in capture order (``photo.order``) and record how each was
    timed (``photo.time_source``); returns notes for the day's warnings.

    The capture time is EXIF ``DateTimeOriginal`` plus its ``OffsetTimeOriginal``
    (Android strips the location from a shared photo, never its capture time). A photo
    without an offset takes the one most of the day's photos carry, else its plain
    camera time stands. A photo with no capture time falls back to its file's mtime,
    and one with neither keeps its input place (the folder's file-name order), after
    the timed ones. Deterministic: ties go by input order."""
    offsets = Counter(p.offset for p in photos if p.taken and p.offset is not None)
    day_offset = min(offsets, key=lambda o: (-offsets[o], o)) if offsets else None
    keys, wall, by_mtime = [], [], []
    for index, p in enumerate(photos):
        instant = None
        if p.taken:
            offset = p.offset if p.offset is not None else day_offset
            instant = p.taken - offset if offset is not None else p.taken
            if offset is None:
                wall.append(p.id)
            p.time_source = TIME_NAME if p.taken_from_name else TIME_EXIF
        else:
            try:
                mtime = Path(p.path).stat().st_mtime
            except OSError:
                mtime = 0
            if mtime > 0:
                instant = datetime.fromtimestamp(mtime, timezone.utc).replace(tzinfo=None)
                p.time_source = TIME_MTIME
                by_mtime.append(p.id)
            else:
                p.time_source = TIME_INPUT
        keys.append((instant is None, instant or datetime.min, index))
    for rank, index in enumerate(sorted(range(len(photos)), key=keys.__getitem__)):
        photos[index].order = rank
    notes = []
    if by_mtime:
        notes.append(
            f"capture time: {', '.join(by_mtime)} carry no EXIF capture time; ordered by "
            "file time (mtime)"
        )
    untimed = [p.id for p in photos if p.time_source == TIME_INPUT]
    if untimed:
        notes.append(
            f"capture time: {', '.join(untimed)} carry no capture or file time; kept in "
            "input order after the timed photos"
        )
    if by_mtime and wall:
        notes.append(
            "capture time: the order is approximate: camera times without a UTC offset "
            "are set against file times"
        )
    return notes


def in_capture_order(photos) -> list[Photo]:
    """``photos`` sorted as :func:`capture_order` numbered them (by capture time, then
    file name, for photos it has not numbered)."""
    return sorted(
        photos, key=lambda p: (p.order < 0, p.order, p.taken is None, p.taken or datetime.min, p.id)
    )


def pixels(photo: Photo) -> Path:
    """The file a photo's published copies and reel still are made from: its
    enhanced file. A photo measured raw has none, and is refused, never published raw."""
    if photo.enhanced is None:
        raise ValueError(f"{photo.id} was not enhanced; refusing to publish the raw photo")
    return photo.enhanced


def export_jpeg(path: Path, target: Path, max_dim: int, quality: int = 90) -> None:
    """Upright JPEG with no EXIF (so no GPS leaves with a published photo)."""
    im = open_upright(path)
    im.thumbnail((max_dim, max_dim), Image.LANCZOS)
    target.parent.mkdir(parents=True, exist_ok=True)
    im.save(target, "JPEG", quality=quality, optimize=True)
