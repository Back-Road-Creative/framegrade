"""Benchmark photo enhancers and clip stabilisers on a folder of real media.

A read-only instrument: it IMPORTS the shipped steps (``photos.develop.develop``,
the ``stabilize`` vidstab argv builders and ``judge_stabilisation`` gate, the
``journal_day.photos`` pick rules, the video-mode grade LUT) and scores them
against free, deterministic alternatives that do not invent detail. Nothing
under ``gomoveshift/`` changes and nothing is uploaded.

Photo candidates (``--methods``): ``raw`` (the file as decoded), ``develop``
(the shipped measured grade), ``classical`` (NL-means denoise, CLAHE on L,
unsharp mask), ``restormer`` / ``scunet`` / ``nafnet`` (non-generative
restoration nets loaded through ``spandrel`` from a weights file),
``lut3d`` (image-adaptive 3D LUT, Zeng et al. 2020, paired/MSE-trained sRGB
model: a regression tone/colour mapper with no spatial synthesis), and
``scunet+develop`` (net denoise, then the shipped grade). GAN / diffusion
super-resolution and face restoration are deliberately absent.

Scores: no-reference IQA through ``pyiqa`` (MUSIQ, CLIP-IQA higher=better;
NIQE, BRISQUE lower=better), fidelity to the decoded source (SSIM higher,
LPIPS lower), the journal pick score (``photos.measure``) and how the top-16
``choose_candidates`` set moves against ``raw``. A metric whose weights cannot
be loaded is reported ``n/a`` with the reason, never silently dropped.

Clip candidates (``--stabilisers``): ``none``, ``vidstab`` (the shipped
two-pass argv), ``vidstab-gated`` (the shipped choice: vidstab kept only when
``judge_stabilisation`` passes), ``deshake`` (ffmpeg) and ``opencv``
(feature track + moving-average trajectory, fixed 4 % zoom). Scored with the
shipped ``shake_residual`` / ``border_coverage`` and, on a ``--synthetic-from``
clip built from a still along a known random camera path, the TRUE residual
(output frames registered against the known input path). Video grade
candidates (``--grades``): ``none``, ``grade-video`` (the shipped video-mode
LUT chain) and ``eq-unsharp`` (a plain ffmpeg baseline), scored with the same
IQA on sampled frames.

Example (owner PC, GPU)::

    python tools/bench_enhance.py --photos D:/originals/day12 --clips D:/clips/day12 \
        --weights D:/bench-weights --out D:/bench-out --device cuda

Writes ``report.md``, ``results.json`` and ``sheets/*.jpg`` (side-by-side crops)
under ``--out``.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic", ".dng"}
CLIP_EXTS = {".mp4", ".mov", ".mkv", ".m4v"}
PHOTO_METHODS = (
    "raw",
    "develop",
    "classical",
    "restormer",
    "scunet",
    "nafnet",
    "lut3d",
    "scunet+develop",
)
STABILISERS = ("none", "vidstab", "vidstab-gated", "deshake", "opencv")
GRADES = ("none", "grade-video", "eq-unsharp")
NR_METRICS = (("musiq", False), ("clipiqa", False), ("niqe", True), ("brisque", True))
FR_METRICS = (("ssim", False), ("lpips", True))
WEIGHT_FILES = {
    "restormer": "restormer_real_denoising.pth",
    "scunet": "scunet_color_real_psnr.pth",
    "nafnet": "NAFNet-SIDD-width64.pth",
    "lut3d_luts": "3dlut_LUTs.pth",
    "lut3d_classifier": "3dlut_classifier.pth",
}
PICK_LIMIT = 16
OPENCV_ZOOM = 1.04
OPENCV_RADIUS = 15
MOTION_WINDOW = 15  # stabilize.MOTION_SMOOTH_WINDOW, checked at run time


# --------------------------------------------------------------------------- helpers (unit-tested)


def moving_average(traj: np.ndarray, window: int) -> np.ndarray:
    """Centred moving average with odd-reflected edges (the ``shake_residual`` smoother)."""
    traj = np.asarray(traj, dtype=np.float64)
    if traj.ndim == 1:
        traj = traj[:, None]
    pad = min(window // 2, len(traj) - 1)
    if pad <= 0:
        return traj.copy()
    padded = np.pad(traj, ((pad, pad), (0, 0)), mode="reflect", reflect_type="odd")
    kernel = np.ones(2 * pad + 1) / (2 * pad + 1)
    return np.stack(
        [np.convolve(padded[:, k], kernel, mode="valid") for k in range(traj.shape[1])], axis=1
    )


def trajectory_residual(traj: np.ndarray, window: int = 15) -> float:
    """RMS (px) of a camera trajectory's deviation from its own moving average."""
    traj = np.asarray(traj, dtype=np.float64)
    if traj.ndim == 1:
        traj = traj[:, None]
    smooth = moving_average(traj, window)
    return float(np.sqrt(np.mean(np.sum((traj - smooth) ** 2, axis=1))))


def output_camera_path(x, y, angle_deg, warps, centre) -> tuple[np.ndarray, np.ndarray]:
    """Camera centre (px) and roll (deg) of each OUTPUT frame of a known-path input.

    Input frame k maps its pixel ``u`` to world ``R(a_k)(u - c) + (x_k, y_k)``;
    ``warps[k]`` is the 2x3 Euclidean warp with ``output_k(u) ~ input_k(W u)``
    (``cv2.findTransformECC(output_k, input_k)``), so the output's centre sits at
    ``R(a_k)(W c - c) + t_k`` and its roll is ``a_k`` plus the warp's angle.
    """
    c = np.asarray(centre, dtype=np.float64)
    pos, roll = [], []
    for xk, yk, ak, w in zip(x, y, angle_deg, warps):
        w = np.asarray(w, dtype=np.float64)
        a = math.radians(ak)
        rot = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
        wc = w[:, :2] @ c + w[:, 2]
        pos.append(rot @ (wc - c) + (xk, yk))
        roll.append(ak + math.degrees(math.atan2(w[1, 0], w[0, 0])))
    return np.asarray(pos), np.asarray(roll)


def make_shake_path(n: int, seed: int, *, pan_px: float, shake_px: float, rot_deg: float) -> dict:
    """Deterministic camera path: a smooth eased pan plus band-limited hand shake.

    Returns ``x``, ``y`` (px), ``angle`` (deg) and the shake-free ``x_smooth``/``y_smooth``.
    """
    rng = np.random.default_rng(seed)
    t = np.linspace(0.0, 1.0, n)
    ease = 0.5 - 0.5 * np.cos(np.pi * t)
    x_smooth = pan_px * ease
    y_smooth = 0.15 * pan_px * np.sin(np.pi * t)

    def shake(scale: float) -> np.ndarray:
        raw = rng.normal(0.0, 1.0, n + 8)
        kernel = np.array([1, 3, 5, 3, 1], dtype=np.float64)
        band = np.convolve(raw, kernel / kernel.sum(), mode="same")[4:-4]
        return scale * band / (band.std() or 1.0)

    jx, jy, ja = shake(shake_px), shake(shake_px), shake(rot_deg)
    return {
        "x": x_smooth + jx,
        "y": y_smooth + jy,
        "angle": ja,
        "x_smooth": x_smooth,
        "y_smooth": y_smooth,
    }


def pick_set_change(base_ids, other_ids) -> dict:
    """How a candidate pick set differs from the baseline set."""
    base, other = set(base_ids), set(other_ids)
    union = base | other
    return {
        "overlap": len(base & other),
        "jaccard": round(len(base & other) / len(union), 3) if union else 1.0,
        "added": sorted(other - base),
        "removed": sorted(base - other),
    }


def best_by(rows: dict, metric: str, lower_better: bool):
    """Name of the row with the best finite ``metric``; None when no row has it."""
    scored = [
        (v[metric], k)
        for k, v in rows.items()
        if isinstance(v.get(metric), (int, float)) and math.isfinite(v[metric])
    ]
    if not scored:
        return None
    return (min if lower_better else max)(scored)[1]


def mean_or_none(values):
    vals = [v for v in values if isinstance(v, (int, float)) and math.isfinite(v)]
    return float(np.mean(vals)) if vals else None


def fmt(v, digits: int = 3) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


def markdown_table(rows: dict, columns: list[tuple[str, str]], name_header: str) -> str:
    """``rows`` maps a row name to {column key: value}; ``columns`` is (key, header)."""
    head = "| " + " | ".join([name_header] + [h for _, h in columns]) + " |"
    rule = "|" + "---|" * (len(columns) + 1)
    lines = [head, rule]
    for name, vals in rows.items():
        lines.append("| " + " | ".join([name] + [fmt(vals.get(k)) for k, _ in columns]) + " |")
    return "\n".join(lines)


def bounded(rgb: np.ndarray, max_dim: int) -> np.ndarray:
    import cv2

    h, w = rgb.shape[:2]
    if max(h, w) <= max_dim:
        return rgb
    k = max_dim / float(max(h, w))
    return cv2.resize(rgb, (round(w * k), round(h * k)), interpolation=cv2.INTER_AREA)


# --------------------------------------------------------------------------- torch plumbing


def _torch_device(name: str):
    import torch

    torch.manual_seed(0)
    torch.use_deterministic_algorithms(True, warn_only=True)
    if name == "auto":
        name = "cuda" if torch.cuda.is_available() else "cpu"
    if name == "cuda":
        torch.backends.cudnn.deterministic = True
        torch.backends.cudnn.benchmark = False
    return torch.device(name)


def _to_tensor(rgb: np.ndarray, device):
    import torch

    return torch.from_numpy(rgb.astype(np.float32) / 255.0).permute(2, 0, 1)[None].to(device)


def _to_rgb(t) -> np.ndarray:
    arr = t.detach().clamp(0, 1)[0].permute(1, 2, 0).cpu().numpy()
    return np.rint(arr * 255.0).astype(np.uint8)


def tiled_infer(model, rgb: np.ndarray, device, tile: int = 256, overlap: int = 32) -> np.ndarray:
    """Run an image-to-image net tile by tile with linear-ramp blending (deterministic)."""
    import torch

    h, w = rgb.shape[:2]
    x = _to_tensor(rgb, device)
    out = torch.zeros_like(x)
    weight = torch.zeros((1, 1, h, w), device=device)
    step = tile - overlap
    ys = list(range(0, max(h - tile, 0) + 1, step)) or [0]
    xs = list(range(0, max(w - tile, 0) + 1, step)) or [0]
    if ys[-1] + tile < h:
        ys.append(h - tile)
    if xs[-1] + tile < w:
        xs.append(w - tile)
    ramp = torch.minimum(
        torch.arange(tile, device=device, dtype=torch.float32) + 1,
        torch.arange(tile, 0, -1, device=device, dtype=torch.float32),
    ).clamp(max=overlap)
    mask = (ramp[:, None] * ramp[None, :])[None, None]
    with torch.inference_mode():
        for y0 in ys:
            for x0 in xs:
                patch = x[:, :, y0 : y0 + tile, x0 : x0 + tile]
                ph, pw = patch.shape[-2:]
                pad_h, pad_w = (-ph) % 16, (-pw) % 16
                if pad_h or pad_w:
                    patch = torch.nn.functional.pad(patch, (0, pad_w, 0, pad_h), mode="reflect")
                res = model(patch)[:, :, :ph, :pw]
                m = mask[:, :, :ph, :pw]
                out[:, :, y0 : y0 + ph, x0 : x0 + pw] += res * m
                weight[:, :, y0 : y0 + ph, x0 : x0 + pw] += m
    return _to_rgb(out / weight.clamp(min=1e-8))


class Lut3d:
    """Image-adaptive 3D LUT (Zeng et al., TPAMI 2020; Apache-2.0), paired sRGB model.

    A small CNN on a 256x256 thumbnail predicts weights for three learned 33^3 LUTs;
    the blended LUT is applied by trilinear lookup. Pure per-pixel colour mapping:
    it cannot add or move spatial detail.
    """

    def __init__(self, luts_path: Path, classifier_path: Path, device):
        import torch
        from torch import nn

        def block(i, o, norm):
            layers = [nn.Conv2d(i, o, 3, stride=2, padding=1), nn.LeakyReLU(0.2)]
            if norm:
                layers.append(nn.InstanceNorm2d(o, affine=True))
            return layers

        self.classifier = nn.Sequential(
            nn.Upsample(size=(256, 256), mode="bilinear"),
            nn.Conv2d(3, 16, 3, stride=2, padding=1),
            nn.LeakyReLU(0.2),
            nn.InstanceNorm2d(16, affine=True),
            *block(16, 32, True),
            *block(32, 64, True),
            *block(64, 128, True),
            *block(128, 128, False),
            nn.Dropout(p=0.5),
            nn.Conv2d(128, 3, 8, padding=0),
        )
        state = torch.load(classifier_path, map_location="cpu", weights_only=True)
        state = {k.removeprefix("model."): v for k, v in state.items()}
        self.classifier.load_state_dict(state)
        self.classifier.eval().to(device)
        luts = torch.load(luts_path, map_location="cpu", weights_only=True)
        self.luts = [luts[str(i)]["LUT"].to(device) for i in range(3)]
        self.device = device

    def __call__(self, rgb: np.ndarray) -> np.ndarray:
        import torch

        x = _to_tensor(rgb, self.device)
        with torch.inference_mode():
            pred = self.classifier(x).squeeze()
            lut = sum(pred[i] * self.luts[i] for i in range(3))  # [3, b, g, r]
            grid = (x.permute(0, 2, 3, 1) * 2.0 - 1.0)[:, None]  # [1,1,H,W,3] as (r,g,b)=(x,y,z)
            out = torch.nn.functional.grid_sample(
                lut[None], grid, mode="bilinear", padding_mode="border", align_corners=True
            )[:, :, 0]
        return _to_rgb(out)


# --------------------------------------------------------------------------- photo methods


@dataclass
class PhotoBench:
    weights: Path
    device_name: str = "auto"
    _cache: dict = field(default_factory=dict)
    skipped: dict = field(default_factory=dict)

    @property
    def device(self):
        if "device" not in self._cache:
            self._cache["device"] = _torch_device(self.device_name)
        return self._cache["device"]

    def _net(self, key: str):
        if key not in self._cache:
            import spandrel

            if not self._cache.get("extra_arches"):
                self._cache["extra_arches"] = True
                try:  # Restormer lives in spandrel's extra-arches package (MIT)
                    import spandrel_extra_arches

                    spandrel_extra_arches.install()
                except ImportError:
                    pass
            path = self.weights / WEIGHT_FILES[key]
            if not path.exists():
                raise FileNotFoundError(f"weights not found: {path}")
            desc = spandrel.ModelLoader().load_from_file(str(path))
            self._cache[key] = desc.model.eval().to(self.device)
        return self._cache[key]

    def _lut3d(self):
        if "lut3d" not in self._cache:
            self._cache["lut3d"] = Lut3d(
                self.weights / WEIGHT_FILES["lut3d_luts"],
                self.weights / WEIGHT_FILES["lut3d_classifier"],
                self.device,
            )
        return self._cache["lut3d"]

    def run(self, method: str, path: Path, raw: np.ndarray) -> np.ndarray:
        from gomoveshift.pipeline.photos import develop as dev

        if method == "raw":
            return raw
        if method == "develop":
            return dev.develop(path).rgb
        if method == "classical":
            return classical(raw)
        if method in ("restormer", "scunet", "nafnet"):
            return tiled_infer(self._net(method), raw, self.device)
        if method == "lut3d":
            return self._lut3d()(raw)
        if method == "scunet+develop":
            den = tiled_infer(self._net("scunet"), raw, self.device)
            decoded = dev.DecodedPhoto(
                rgb=den,
                path=path,
                decoder="bench",
                width=den.shape[1],
                height=den.shape[0],
                bit_depth=8,
                is_raw=False,
            )
            return dev.develop(decoded).rgb
        raise ValueError(f"unknown method {method}")


def classical(rgb: np.ndarray) -> np.ndarray:
    """NL-means colour denoise -> CLAHE on Lab L -> unsharp mask (fixed, deterministic)."""
    import cv2

    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    bgr = cv2.fastNlMeansDenoisingColored(bgr, None, 3, 3, 7, 21)
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    lab[..., 0] = cv2.createCLAHE(clipLimit=1.5, tileGridSize=(8, 8)).apply(lab[..., 0])
    bgr = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
    blur = cv2.GaussianBlur(bgr, (0, 0), 1.2)
    bgr = cv2.addWeighted(bgr, 1.5, blur, -0.5, 0)
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)


# --------------------------------------------------------------------------- IQA


class Scorer:
    def __init__(self, device_name: str, metrics):
        self.device_name = device_name
        self.wanted = metrics
        self.metrics: dict = {}
        self.unavailable: dict = {}

    def _metric(self, name: str):
        if name in self.metrics or name in self.unavailable:
            return self.metrics.get(name)
        try:
            import pyiqa

            self.metrics[name] = pyiqa.create_metric(name, device=_torch_device(self.device_name))
        except Exception as exc:  # missing weights / no network: say so, never drop silently
            self.unavailable[name] = f"{type(exc).__name__}: {str(exc)[:160]}"
            print(f"[bench] metric {name} unavailable: {self.unavailable[name]}", file=sys.stderr)
        return self.metrics.get(name)

    def score(self, rgb: np.ndarray, ref: np.ndarray | None) -> dict:
        import torch

        out: dict = {}
        x = _to_tensor(rgb, "cpu")
        for name, _lower in NR_METRICS:
            if name not in self.wanted:
                continue
            m = self._metric(name)
            if m is not None:
                with torch.inference_mode():
                    out[name] = float(m(x.to(m.device)))
        if ref is not None:
            r = _to_tensor(ref, "cpu")
            for name, _lower in FR_METRICS:
                if name not in self.wanted:
                    continue
                m = self._metric(name)
                if m is not None:
                    with torch.inference_mode():
                        out[name] = float(m(x.to(m.device), r.to(m.device)))
        return out


# --------------------------------------------------------------------------- contact sheets


def _label(img: np.ndarray, text: str) -> np.ndarray:
    import cv2

    img = img.copy()
    cv2.rectangle(img, (0, 0), (img.shape[1], 26), (0, 0, 0), -1)
    cv2.putText(img, text, (6, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    return img


def detail_crop_box(rgb: np.ndarray, size: int) -> tuple[int, int]:
    """Top-left of the ``size`` square with the most edge energy (where halos show)."""
    import cv2

    grey = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    energy = np.abs(cv2.Laplacian(grey, cv2.CV_32F))
    integ = cv2.integral(energy)
    h, w = grey.shape
    best, at = -1.0, (0, 0)
    stride = max(size // 4, 1)
    for y in range(0, max(h - size, 0) + 1, stride):
        for x in range(0, max(w - size, 0) + 1, stride):
            s = integ[y + size, x + size] - integ[y, x + size] - integ[y + size, x] + integ[y, x]
            if s > best:
                best, at = s, (y, x)
    return at


def contact_sheet(outputs: dict, crop: int = 360, thumb_w: int = 360) -> np.ndarray:
    """Row 1: whole frames; row 2: 1:1 crops of the busiest region of ``raw``."""
    import cv2

    raw = outputs["raw"]
    crop = min(crop, *raw.shape[:2])
    y, x = detail_crop_box(raw, crop)
    tops, crops = [], []
    for name, rgb in outputs.items():
        rgb = (
            rgb if rgb.shape[:2] == raw.shape[:2] else cv2.resize(rgb, (raw.shape[1], raw.shape[0]))
        )
        th = round(rgb.shape[0] * thumb_w / rgb.shape[1])
        tops.append(_label(cv2.resize(rgb, (thumb_w, th), interpolation=cv2.INTER_AREA), name))
        c = rgb[y : y + crop, x : x + crop]
        crops.append(
            _label(
                cv2.resize(c, (thumb_w, thumb_w), interpolation=cv2.INTER_NEAREST), name + " 1:1"
            )
        )
    return np.vstack([np.hstack(tops), np.hstack(crops)])


# --------------------------------------------------------------------------- photo bench


def list_media(folder: Path | None, exts) -> list[Path]:
    if folder is None:
        return []
    return sorted(p for p in folder.rglob("*") if p.suffix.lower() in exts)


MEASURE_FIELDS = ("width", "height", "sharpness", "exposure", "colour", "phash", "faces")


def _bench_one(args, out: Path, src: Path, bench, scorer, failed: dict) -> dict:
    """Run every method on one photo; score, pick-measure and sheet it, then drop the outputs."""
    import cv2
    from PIL import Image

    from gomoveshift.journal_day import photos as jp
    from gomoveshift.pipeline.photos import develop as dev

    raw = dev.decode(src).rgb
    raw = raw if raw.dtype == np.uint8 else np.rint(raw / 257.0).astype(np.uint8)
    path = src
    if args.max_dim:
        raw = bounded(raw, args.max_dim)
        path = out / "inputs" / f"{src.stem}.png"  # develop re-decodes from this file
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(raw).save(path)
    outputs: dict = {}
    rec: dict = {"scores": {}, "sec": {}, "measure": {}}
    for method in args.methods:
        if method in failed:
            continue
        t0 = time.perf_counter()
        try:
            outputs[method] = bench.run(method, path, raw)
        except Exception as exc:
            failed[method] = f"{type(exc).__name__}: {str(exc)[:200]}"
            print(f"[bench] method {method} skipped: {failed[method]}", file=sys.stderr)
            continue
        rec["sec"][method] = time.perf_counter() - t0
        mdir = out / "photos" / method.replace("+", "_")
        mdir.mkdir(parents=True, exist_ok=True)
        png = mdir / f"{src.stem}.png"
        Image.fromarray(outputs[method]).save(png)
        photo = jp.measure(png)  # the journal pick measure, on this method's own pixels
        rec["measure"][method] = {k: getattr(photo, k) for k in MEASURE_FIELDS}
        if not args.keep_outputs:
            png.unlink()
    ref = bounded(raw, args.score_max_dim)
    for method, rgb in outputs.items():
        small = bounded(rgb, args.score_max_dim)
        if small.shape != ref.shape:
            small = cv2.resize(small, (ref.shape[1], ref.shape[0]), interpolation=cv2.INTER_AREA)
        rec["scores"][method] = scorer.score(small, ref)
    sheet = contact_sheet(outputs)
    cv2.imwrite(
        str(out / "sheets" / f"{src.stem}.jpg"),
        cv2.cvtColor(sheet, cv2.COLOR_RGB2BGR),
        [cv2.IMWRITE_JPEG_QUALITY, 90],
    )
    if args.max_dim and not args.keep_outputs:
        path.unlink()
    return rec


def bench_photos(args, out: Path) -> dict:
    from gomoveshift.journal_day import photos as jp

    paths = list_media(args.photos, PHOTO_EXTS)[: args.limit or None]
    bench = PhotoBench(args.weights, args.device)
    scorer = Scorer(args.device, set(args.metrics))
    per_photo: dict = {}
    timings: dict = {m: [] for m in args.methods}
    measured: dict = {m: [] for m in args.methods}
    failed: dict = {}
    (out / "sheets").mkdir(parents=True, exist_ok=True)
    partial = out / "partial"
    partial.mkdir(exist_ok=True)
    for i, src in enumerate(paths, 1):
        done = partial / f"{src.stem}.json"
        if done.exists():  # resume: a photo already scored in an earlier run
            rec = json.loads(done.read_text(encoding="utf-8"))
        else:
            rec = _bench_one(args, out, src, bench, scorer, failed)
            done.write_text(json.dumps(rec), encoding="utf-8")
        per_photo[src.name] = rec["scores"]
        for method, sec in rec["sec"].items():
            timings[method].append(sec)
        for method, attrs in rec["measure"].items():
            measured[method].append(jp.Photo(path=Path(f"{src.stem}.png"), **attrs))
        print(f"[bench] photo {i}/{len(paths)} {src.name}", file=sys.stderr)

    # top-16 pick set per method, measured on each method's own output
    picks: dict = {}
    for method in args.methods:
        if not measured[method]:
            continue
        jp.mark_duplicates(measured[method])
        chosen = jp.choose_candidates(measured[method], limit=PICK_LIMIT)
        picks[method] = {
            "ids": [p.path.stem for p in chosen],
            "mean_pick_score": float(np.mean([p.score for p in measured[method]])),
        }
    summary: dict = {}
    for method in args.methods:
        if method in failed and not timings[method]:
            continue
        vals = [per_photo[n][method] for n in per_photo if method in per_photo[n]]
        row = {k: mean_or_none([v.get(k) for v in vals]) for k, _ in NR_METRICS + FR_METRICS}
        row["sec_per_photo"] = mean_or_none(timings[method])
        if method in picks:
            row["pick_score"] = picks[method]["mean_pick_score"]
            if "raw" in picks:
                ch = pick_set_change(picks["raw"]["ids"], picks[method]["ids"])
                row["top16_overlap"] = ch["overlap"]
                picks[method]["vs_raw"] = ch
        # how often this method beats raw per photo, per metric
        for k, lower in NR_METRICS:
            wins = [
                (v[method][k] < v["raw"][k]) if lower else (v[method][k] > v["raw"][k])
                for v in per_photo.values()
                if method in v and "raw" in v and k in v[method] and k in v["raw"]
            ]
            row[f"{k}_beats_raw"] = f"{sum(wins)}/{len(wins)}" if wins and method != "raw" else None
        summary[method] = row
    return {
        "photos": [p.name for p in paths],
        "summary": summary,
        "per_photo": per_photo,
        "picks": picks,
        "skipped_methods": failed,
        "unavailable_metrics": scorer.unavailable,
        "device": str(bench.device) if bench._cache.get("device") else args.device,
    }


# --------------------------------------------------------------------------- video


def _ffmpeg(argv: list, timeout: int = 3600) -> None:
    res = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0:
        raise RuntimeError(f"{argv[0]} rc={res.returncode}: {res.stderr[-1500:]}")


def _encode_args(src: Path) -> list:
    from gomoveshift.pipeline import stabilize as st

    return st.intermediate_video_args(st.probe_stream_spec(src))


def _probe(path: Path) -> tuple[int, int, float]:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,r_frame_rate",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    s = json.loads(res.stdout)["streams"][0]
    num, den = s["r_frame_rate"].split("/")
    return int(s["width"]), int(s["height"]), float(num) / float(den)


def read_frames(path: Path, width: int, height: int, max_frames: int, grey: bool) -> list:
    pix, ch = ("gray", 1) if grey else ("rgb24", 3)
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-frames:v",
            str(max_frames),
            "-vf",
            f"scale={width}:{height}",
            "-pix_fmt",
            pix,
            "-f",
            "rawvideo",
            "-",
        ],
        capture_output=True,
        check=True,
    )
    size = width * height * ch
    shape = (height, width) if grey else (height, width, 3)
    return [
        np.frombuffer(res.stdout, np.uint8, size, i * size).reshape(shape)
        for i in range(len(res.stdout) // size)
    ]


def make_synthetic_clip(
    photo: Path, out: Path, seed: int = 7, frames: int = 180, fps: int = 30
) -> dict:
    """Clip of ``frames`` 1280x720 views of a still along a known shaky path (output px)."""
    import cv2

    from gomoveshift.pipeline.photos import develop as dev

    src = dev.decode(photo).rgb
    src = src if src.dtype == np.uint8 else np.rint(src / 257.0).astype(np.uint8)
    ow, oh = 1280, 720
    scale = min(src.shape[1] * 0.55 / ow, src.shape[0] * 0.55 / oh)  # source px per output px
    path = make_shake_path(
        frames, seed, pan_px=0.35 * src.shape[1] / scale, shake_px=6.0, rot_deg=0.35
    )
    cx0 = src.shape[1] / 2 - 0.175 * src.shape[1]
    cy0 = src.shape[0] / 2
    proc = subprocess.Popen(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{ow}x{oh}",
            "-r",
            str(fps),
            "-i",
            "-",
            "-c:v",
            "libx264",
            "-crf",
            "12",
            "-preset",
            "medium",
            "-pix_fmt",
            "yuv420p",
            str(out),
        ],
        stdin=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    for k in range(frames):
        cx = cx0 + path["x"][k] * scale
        cy = cy0 + path["y"][k] * scale
        # output pixel (u,v) samples source at centre + R(angle) * scale * (u-ow/2, v-oh/2)
        a = math.radians(path["angle"][k])
        c, s = math.cos(a) * scale, math.sin(a) * scale
        m = np.array([[c, -s, cx - c * ow / 2 + s * oh / 2], [s, c, cy - s * ow / 2 - c * oh / 2]])
        frame = cv2.warpAffine(
            src,
            m,
            (ow, oh),
            flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
            borderMode=cv2.BORDER_REFLECT,
        )
        proc.stdin.write(frame.tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("synthetic clip encode failed")
    meta = {k: [float(v) for v in vals] for k, vals in path.items()}
    meta.update({"source": photo.name, "width": ow, "height": oh, "fps": fps, "seed": seed})
    out.with_suffix(".path.json").write_text(json.dumps(meta))
    return meta


def stabilise_opencv(src: Path, dst: Path) -> None:
    """Feature track (Shi-Tomasi + LK) -> partial affine per pair -> moving-average path -> warp."""
    import cv2

    w, h, fps = _probe(src)
    frames = read_frames(src, w, h, 100000, grey=False)
    transforms = []
    prev = cv2.cvtColor(frames[0], cv2.COLOR_RGB2GRAY)
    for f in frames[1:]:
        cur = cv2.cvtColor(f, cv2.COLOR_RGB2GRAY)
        pts = cv2.goodFeaturesToTrack(
            prev, maxCorners=400, qualityLevel=0.01, minDistance=20, blockSize=3
        )
        dx = dy = da = 0.0
        if pts is not None and len(pts) >= 8:
            nxt, status, _ = cv2.calcOpticalFlowPyrLK(prev, cur, pts, None)
            good = status.ravel() == 1
            if good.sum() >= 8:
                m, _ = cv2.estimateAffinePartial2D(
                    pts[good], nxt[good], method=cv2.RANSAC, ransacReprojThreshold=3.0
                )
                if m is not None:
                    dx, dy, da = m[0, 2], m[1, 2], math.atan2(m[1, 0], m[0, 0])
        transforms.append((dx, dy, da))
        prev = cur
    tr = np.asarray(transforms, dtype=np.float64)
    # camera position of frame k (content motion accumulated since frame 0)
    pos = np.vstack([np.zeros((1, 3)), np.cumsum(tr, axis=0)])
    correction = moving_average(pos, 2 * OPENCV_RADIUS + 1) - pos
    proc = subprocess.Popen(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{w}x{h}",
            "-r",
            f"{fps}",
            "-i",
            "-",
            "-i",
            str(src),
            "-map",
            "0:v",
            "-map",
            "1:a?",
            *_encode_args(src),
            "-c:a",
            "copy",
            str(dst),
        ],
        stdin=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    zoom3 = np.vstack([cv2.getRotationMatrix2D((w / 2, h / 2), 0, OPENCV_ZOOM), [0, 0, 1]])
    for k, f in enumerate(frames):
        dx, dy, da = correction[k]
        m = np.array(
            [[math.cos(da), -math.sin(da), dx], [math.sin(da), math.cos(da), dy], [0, 0, 1]]
        )
        out = cv2.warpAffine(f, (zoom3 @ m)[:2], (w, h), borderMode=cv2.BORDER_CONSTANT)
        proc.stdin.write(out.tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError("opencv stabilise encode failed")


def stabilise(name: str, src: Path, dst: Path) -> dict:
    """Write ``dst`` for stabiliser ``name``; returns notes (gate record for the gated choice)."""
    from gomoveshift.pipeline import stabilize as st

    if name == "none":
        shutil.copyfile(src, dst)
        return {}
    if name in ("vidstab", "vidstab-gated"):
        caps = st.probe_ffmpeg_filters()
        trf = dst.with_suffix(".trf")
        _ffmpeg(st.build_vidstabdetect_argv(src, trf, caps))
        _ffmpeg(
            st.build_vidstabtransform_argv(src, trf, dst, caps, stream=st.probe_stream_spec(src))
        )
        trf.unlink(missing_ok=True)
        if name == "vidstab":
            return {}
        gate = st.judge_stabilisation(src, dst)
        if not gate.passed:
            shutil.copyfile(src, dst)
        return {"gate_passed": gate.passed, "gate_reason": gate.reason}
    if name == "deshake":
        _ffmpeg(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(src),
                "-vf",
                "deshake",
                *_encode_args(src),
                "-c:a",
                "copy",
                str(dst),
            ]
        )
        return {}
    if name == "opencv":
        stabilise_opencv(src, dst)
        return {}
    raise ValueError(f"unknown stabiliser {name}")


def synthetic_true_residual(meta: dict, src: Path, out: Path) -> tuple[float, float]:
    """Residual shake of ``out`` against the KNOWN camera path of the synthetic ``src``.

    Every output frame is registered to the input frame it came from (Euclidean ECC,
    phase-correlation start, at 640 px) and composed with that frame's known pose,
    giving the output camera's true centre and roll. Returns (translation residual in
    output px, roll residual in degrees), both against a ``MOTION_SMOOTH_WINDOW`` mean.
    """
    import cv2

    from gomoveshift.pipeline import stabilize as st

    w, h = 640, 360
    k_scale = meta["width"] / w
    a = read_frames(src, w, h, 100000, grey=True)
    b = read_frames(out, w, h, 100000, grey=True)
    n = min(len(a), len(b))
    win = cv2.createHanningWindow((w, h), cv2.CV_32F)
    crit = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 100, 1e-6)
    warps = []
    for k in range(n):
        fa, fb = a[k].astype(np.float32), b[k].astype(np.float32)
        (dx, dy), _ = cv2.phaseCorrelate(fa, fb, win)
        warp = np.array([[1, 0, -dx], [0, 1, -dy]], dtype=np.float32)
        try:
            _, warp = cv2.findTransformECC(fb, fa, warp, cv2.MOTION_EUCLIDEAN, crit, None, 5)
        except cv2.error:
            pass  # keep the phase-correlation translation
        full = warp.astype(np.float64)
        full[:, 2] *= k_scale
        warps.append(full)
    centre = (meta["width"] / 2.0, meta["height"] / 2.0)
    pos, roll = output_camera_path(meta["x"][:n], meta["y"][:n], meta["angle"][:n], warps, centre)
    if st.MOTION_SMOOTH_WINDOW != MOTION_WINDOW:
        raise RuntimeError("stabilize.MOTION_SMOOTH_WINDOW moved; update MOTION_WINDOW")
    return trajectory_residual(pos, MOTION_WINDOW), trajectory_residual(roll, MOTION_WINDOW)


def grade_clip(name: str, src: Path, dst: Path, work: Path) -> None:
    from gomoveshift.pipeline.color_analysis import aggregate_segment_stats, analyze_frame
    from gomoveshift.pipeline.color_correction import (
        GRADE_MODE_VIDEO,
        compute_correction,
        params_to_lut3d_cube,
    )
    from gomoveshift.pipeline.color_filters import build_filter_chain

    if name == "none":
        shutil.copyfile(src, dst)
        return
    if name == "eq-unsharp":
        vf = "eq=contrast=1.06:saturation=1.10,unsharp=5:5:0.6:5:5:0.0"
    elif name == "grade-video":
        w, h, _fps = _probe(src)
        frames = read_frames(src, w, h, 100000, grey=False)
        sample = frames[:: max(1, len(frames) // 12)]
        stats = aggregate_segment_stats([analyze_frame(f) for f in sample])
        params = compute_correction(stats, mode=GRADE_MODE_VIDEO, frame_width=w)
        lut = params_to_lut3d_cube(params, output_path=work / f"{src.stem}.cube")
        vf = build_filter_chain([params], lut_paths=[lut])
    else:
        raise ValueError(f"unknown grade {name}")
    _ffmpeg(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(src),
            "-vf",
            vf,
            *_encode_args(src),
            "-c:a",
            "copy",
            str(dst),
        ]
    )


def bench_clips(args, out: Path) -> dict:
    from gomoveshift.pipeline import stabilize as st

    clips: list[tuple[Path, dict | None]] = [(p, None) for p in list_media(args.clips, CLIP_EXTS)]
    vdir = out / "video"
    vdir.mkdir(parents=True, exist_ok=True)
    for seed in args.synthetic_seeds if args.synthetic_from else ():
        syn = vdir / f"synthetic_shaky_seed{seed}.mp4"
        meta = make_synthetic_clip(args.synthetic_from, syn, seed=seed)
        clips.append((syn, meta))
    scorer = Scorer(args.device, set(args.metrics))
    stab: dict = {}
    grades: dict = {}
    for clip, meta in clips:
        label = clip.name + (" (synthetic)" if meta else "")
        stab[label] = {}
        if meta:  # the floor: a perfect stabiliser lands exactly on the shake-free path
            smooth = np.stack([meta["x_smooth"], meta["y_smooth"]], axis=1)
            stab[label]["ideal (shake-free path)"] = {
                "true_residual": trajectory_residual(smooth, MOTION_WINDOW),
                "true_roll_residual": 0.0,
            }
        for name in args.stabilisers:
            dst = vdir / f"{clip.stem}.{name}.mp4"
            t0 = time.perf_counter()
            try:
                notes = stabilise(name, clip, dst)
            except Exception as exc:
                stab[label][name] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
                continue
            row = {"sec": time.perf_counter() - t0, **notes}
            frames = st.read_grey_frames(dst)
            row["shake_residual"] = st.shake_residual(frames)
            row["border_coverage"] = st.border_coverage(frames)
            if meta:
                row["true_residual"], row["true_roll_residual"] = synthetic_true_residual(
                    meta, clip, dst
                )
            stab[label][name] = row
        grades[label] = {}
        w, h, _ = _probe(clip)
        ref_frames = None
        for name in args.grades:
            dst = vdir / f"{clip.stem}.grade-{name}.mp4"
            t0 = time.perf_counter()
            try:
                grade_clip(name, clip, dst, vdir)
            except Exception as exc:
                grades[label][name] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
                continue
            sec = time.perf_counter() - t0
            frames = read_frames(dst, w, h, 100000, grey=False)
            idx = np.linspace(0, len(frames) - 1, num=min(8, len(frames))).round().astype(int)
            if ref_frames is None:
                ref_frames = read_frames(clip, w, h, 100000, grey=False)
            scores = [
                scorer.score(
                    bounded(frames[i], args.score_max_dim),
                    bounded(ref_frames[i], args.score_max_dim),
                )
                for i in idx
            ]
            grades[label][name] = {
                k: mean_or_none([s.get(k) for s in scores]) for k, _ in NR_METRICS + FR_METRICS
            }
            grades[label][name]["sec"] = sec
    return {"stabilise": stab, "grade": grades, "unavailable_metrics": scorer.unavailable}


# --------------------------------------------------------------------------- report


GYROFLOW_NOTE = (
    "Gyroflow is not run: its docs (docs.gyroflow.xyz, supported cameras > mobile phones) "
    "say phone footage needs an app that records gyro alongside the video, and that it will "
    "not work if in-phone stabilisation was on; the stock Samsung camera app is not listed."
)


def write_report(results: dict, out: Path) -> str:
    lines = ["# Enhance / stabilise benchmark", ""]
    ph = results.get("photos")
    if ph:
        cols = [
            ("musiq", "MUSIQ ↑"),
            ("clipiqa", "CLIP-IQA ↑"),
            ("niqe", "NIQE ↓"),
            ("brisque", "BRISQUE ↓"),
            ("ssim", "SSIM vs src ↑"),
            ("lpips", "LPIPS vs src ↓"),
            ("pick_score", "pick score ↑"),
            ("top16_overlap", f"top-{PICK_LIMIT} = raw"),
            ("musiq_beats_raw", "MUSIQ>raw"),
            ("niqe_beats_raw", "NIQE<raw"),
            ("sec_per_photo", "s/photo"),
        ]
        lines += [
            f"## Photos ({len(ph['photos'])}, device {ph['device']})",
            "",
            markdown_table(ph["summary"], cols, "method"),
            "",
        ]
        for k, lower in NR_METRICS:
            lines.append(f"- best {k}: {best_by(ph['summary'], k, lower) or 'n/a'}")
        for name, why in {**ph["skipped_methods"], **ph["unavailable_metrics"]}.items():
            lines.append(f"- not measured: {name} ({why})")
        lines += [
            "",
            "Contact sheets: `sheets/` (top row whole frame, bottom row 1:1 crop of the busiest region).",
            "",
        ]
    vid = results.get("video")
    if vid:
        lines += ["## Stabilisation", ""]
        for clip, rows in vid["stabilise"].items():
            lines += [
                f"### {clip}",
                "",
                markdown_table(
                    rows,
                    [
                        ("shake_residual", "shake residual px@160 ↓"),
                        ("true_residual", "true residual px@1280 ↓"),
                        ("true_roll_residual", "true roll residual ° ↓"),
                        ("border_coverage", "black border ↓"),
                        ("gate_passed", "gate kept"),
                        ("sec", "s"),
                    ],
                    "stabiliser",
                ),
                "",
            ]
        syn = [rows for clip, rows in vid["stabilise"].items() if clip.endswith("(synthetic)")]
        if len(syn) > 1:
            names = list(syn[0])
            mean_rows = {
                n: {
                    k: mean_or_none([r.get(n, {}).get(k) for r in syn])
                    for k in (
                        "shake_residual",
                        "true_residual",
                        "true_roll_residual",
                        "border_coverage",
                    )
                }
                for n in names
            }
            lines += [
                f"### mean over {len(syn)} synthetic clips",
                "",
                markdown_table(
                    mean_rows,
                    [
                        ("shake_residual", "shake residual px@160 ↓"),
                        ("true_residual", "true residual px@1280 ↓"),
                        ("true_roll_residual", "true roll residual ° ↓"),
                        ("border_coverage", "black border ↓"),
                    ],
                    "stabiliser",
                ),
                "",
            ]
        lines += ["## Video grade", ""]
        for clip, rows in vid["grade"].items():
            lines += [
                f"### {clip}",
                "",
                markdown_table(
                    rows,
                    [
                        ("musiq", "MUSIQ ↑"),
                        ("clipiqa", "CLIP-IQA ↑"),
                        ("niqe", "NIQE ↓"),
                        ("brisque", "BRISQUE ↓"),
                        ("ssim", "SSIM vs src ↑"),
                        ("lpips", "LPIPS vs src ↓"),
                        ("sec", "s"),
                    ],
                    "grade",
                ),
                "",
            ]
        lines += [f"- {GYROFLOW_NOTE}", ""]
    text = "\n".join(lines)
    (out / "report.md").write_text(text, encoding="utf-8")
    return text


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--photos", type=Path, help="folder of photos (recursive)")
    ap.add_argument("--clips", type=Path, help="folder of video clips (recursive)")
    ap.add_argument(
        "--synthetic-from", type=Path, help="build a known-path shaky clip from this photo"
    )
    ap.add_argument(
        "--synthetic-seeds",
        type=int,
        nargs="+",
        default=[7],
        help="one synthetic clip per seed (each a different random shake path)",
    )
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument(
        "--weights",
        type=Path,
        default=Path("bench-weights"),
        help=f"folder holding {sorted(WEIGHT_FILES.values())}",
    )
    ap.add_argument("--device", default="auto", choices=("auto", "cpu", "cuda"))
    ap.add_argument("--methods", nargs="+", default=list(PHOTO_METHODS), choices=PHOTO_METHODS)
    ap.add_argument("--stabilisers", nargs="+", default=list(STABILISERS), choices=STABILISERS)
    ap.add_argument("--grades", nargs="+", default=list(GRADES), choices=GRADES)
    ap.add_argument("--metrics", nargs="+", default=[m for m, _ in NR_METRICS + FR_METRICS])
    ap.add_argument(
        "--score-max-dim",
        type=int,
        default=2048,
        help="IQA runs on frames bounded to this long side",
    )
    ap.add_argument(
        "--max-dim",
        type=int,
        default=0,
        help="downscale every input to this long side before ALL methods (0 = native)",
    )
    ap.add_argument(
        "--keep-outputs", action="store_true", help="keep every method's PNG under photos/"
    )
    ap.add_argument("--limit", type=int, default=0, help="first N photos only (0 = all)")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if not (args.photos or args.clips or args.synthetic_from):
        print("give --photos and/or --clips / --synthetic-from", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    results: dict = {}
    if args.photos:
        results["photos"] = bench_photos(args, args.out)
    if args.clips or args.synthetic_from:
        results["video"] = bench_clips(args, args.out)
    (args.out / "results.json").write_text(
        json.dumps(results, indent=1, default=str), encoding="utf-8"
    )
    print(write_report(results, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
