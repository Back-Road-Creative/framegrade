"""Hand-held look-alike photos (same scene, a few steps or a slight turn apart) are
marked as duplicates although their pHash is far apart; unrelated scenes never are.
Synthetic images only."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from gomoveshift.journal_day import photos as ph

W, H = 640, 480


def _textured(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((H, W, 3), 120, np.uint8)
    for _ in range(60):
        colour = tuple(int(c) for c in rng.integers(30, 230, 3))
        x, y = int(rng.integers(0, W)), int(rng.integers(0, H))
        cv2.rectangle(
            img,
            (x, y),
            (x + int(rng.integers(15, 120)), y + int(rng.integers(15, 120))),
            colour,
            -1,
        )
    return img


def _turned(img: np.ndarray, angle=4.0, dx=25, dy=-15, gain=1.2) -> np.ndarray:
    m = cv2.getRotationMatrix2D((W / 2, H / 2), angle, 1.08)
    m[:, 2] += (dx, dy)
    out = cv2.warpAffine(img, m, (W, H), borderMode=cv2.BORDER_REFLECT)
    return np.clip(out.astype(np.float32) * gain, 0, 255).astype(np.uint8)


def _road(structure: int, texture: int, shift: int = 0) -> np.ndarray:
    """A low-detail scene: sky, horizon, a road wedge and posts from ``structure``;
    soft noise from ``texture`` (a different frame of the same view)."""
    s = np.random.default_rng(structure)
    t = np.random.default_rng(texture)
    horizon = int(s.integers(150, 300))
    img = np.zeros((H, W, 3), np.uint8)
    img[:horizon] = (170, 175, 180)
    img[horizon:] = tuple(int(c) for c in s.integers(40, 110, 3))
    vx = int(s.integers(200, 440)) + shift
    cv2.fillPoly(
        img, [np.array([[vx - 8, horizon], [vx + 8, horizon], [W, H], [0, H]])], (110, 112, 115)
    )
    for _ in range(int(s.integers(4, 9))):
        x = int(s.integers(20, W - 20)) + shift
        cv2.line(img, (x, horizon), (x, horizon - int(s.integers(40, 120))), (30, 30, 30), 5)
    noise = t.normal(0, 6, (H, W, 1)).astype(np.float32)
    noise = cv2.GaussianBlur(noise, (0, 0), 3)[..., None] * 3
    return np.clip(img.astype(np.float32) + noise, 0, 255).astype(np.uint8)


def _photo(tmp: Path, name: str, rgb: np.ndarray, taken: datetime | None = None) -> ph.Photo:
    path = tmp / name
    Image.fromarray(rgb).save(path, quality=92)
    photo = ph.measure(path)
    photo.taken = taken
    return photo


def _marked(photos: list[ph.Photo]) -> dict[str, str | None]:
    ph.mark_duplicates(photos)
    return {p.id: p.duplicate_of for p in photos}


def test_turned_shot_of_the_same_scene_is_a_duplicate(tmp_path):
    base = _textured(7)
    a = _photo(tmp_path, "a.jpg", base)
    b = _photo(tmp_path, "b.jpg", _turned(base))
    assert ph.hamming(a.phash, b.phash) > ph.NEAR_DUPLICATE_BITS  # pHash alone would miss it
    marked = _marked([a, b])
    assert sorted(v for v in marked.values() if v) in (["a.jpg"], ["b.jpg"])
    kept = max((a, b), key=lambda p: (p.score, p.id))
    assert marked[kept.id] is None


def test_same_view_a_few_steps_apart_is_a_duplicate(tmp_path):
    a = _photo(tmp_path, "a.jpg", _road(3, 100))
    b = _photo(tmp_path, "b.jpg", _road(3, 200, shift=14))
    assert ph.hamming(a.phash, b.phash) > ph.NEAR_DUPLICATE_BITS
    assert len([v for v in _marked([a, b]).values() if v]) == 1


def test_different_scenes_are_never_duplicates(tmp_path):
    photos = [
        _photo(tmp_path, "a.jpg", _textured(7)),
        _photo(tmp_path, "b.jpg", _textured(8)),
        _photo(tmp_path, "c.jpg", _road(3, 100)),
        _photo(tmp_path, "d.jpg", _road(4, 100)),
        _photo(tmp_path, "e.jpg", _road(5, 100)),
    ]
    assert not any(_marked(photos).values())


def test_look_alikes_far_apart_in_time_are_kept(tmp_path):
    base = _textured(7)
    t0 = datetime(2026, 12, 9, 10, 0, 0)
    a = _photo(tmp_path, "a.jpg", base, t0)
    b = _photo(tmp_path, "b.jpg", _turned(base), t0 + timedelta(hours=5))
    assert not any(_marked([a, b]).values())


def test_unreadable_file_does_not_stop_the_pass(tmp_path):
    base = _textured(7)
    a = _photo(tmp_path, "a.jpg", base)
    b = _photo(tmp_path, "b.jpg", _turned(base))
    b.path.write_bytes(b"not an image")
    marked = _marked([a, b])  # must not raise
    assert marked["a.jpg"] is None
