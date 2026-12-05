"""A day reel's phone clip is stabilised (vidstab, kept only when it measurably
steadied the clip) and given the measured grade in its video mode, before its
privacy render; a host without libvidstab is refused loudly, never passed through."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np
import pytest

from gomoveshift.cli.handlers import doctor
from gomoveshift.pipeline import clip_grade, preflight, stabilize
from gomoveshift.publishing import day_reels

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")

W, H = 320, 240


def _clip(path: Path, jitter: int = 0, frames: int = 60, dull: bool = False) -> Path:
    """A textured scene filmed by a hand that shakes ``jitter`` px (0: a tripod)."""
    rng = np.random.default_rng(1)
    grain = cv2.GaussianBlur((rng.random((H + 40, W + 40)) * 255).astype(np.uint8), (0, 0), 2)
    scene = cv2.cvtColor(cv2.normalize(grain, None, 0, 255, cv2.NORM_MINMAX), cv2.COLOR_GRAY2RGB)
    for _ in range(25):
        a, b = rng.integers(0, W, 2), rng.integers(0, W, 2)
        colour = tuple(int(c) for c in rng.integers(0, 255, 3))
        cv2.rectangle(scene, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), colour, -1)
    if dull:
        scene = (100 + scene.astype(np.float32) * 0.2).astype(np.uint8)
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24"]
    cmd += ["-s", f"{W}x{H}", "-r", "30", "-i", "-", "-c:v", "libx264", "-crf", "16"]
    cmd += ["-pix_fmt", "yuv420p", "-color_range", "tv", str(path)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    shake = np.random.default_rng(2)
    for _ in range(frames):
        dx, dy = (int(v) for v in shake.integers(-jitter, jitter + 1, 2)) if jitter else (0, 0)
        proc.stdin.write(np.ascontiguousarray(scene[20 + dy : 20 + dy + H, 20 + dx : 20 + dx + W]))
    proc.stdin.close()
    assert proc.wait() == 0
    return path


def _luma(path: Path) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, np.uint8)


def _caps(*names):
    return stabilize.FfmpegFilterCapabilities(frozenset(names))


ALL = _caps("vidstabdetect", "vidstabtransform", "lut3d")


# --- stabilise ---------------------------------------------------------------


@needs_ffmpeg
def test_a_shaky_clip_is_stabilised_and_the_numbers_are_kept(tmp_path):
    src = _clip(tmp_path / "shaky.mp4", jitter=6)
    out, record = stabilize.stabilise_clip(src, tmp_path / "work")
    assert out != src and out.is_file() and out.parent == tmp_path / "work"
    assert record["applied"] is True and record["method"] == "vidstab"
    assert record["output_residual"] <= record["input_residual"] * 0.75
    assert record["border_coverage"] <= stabilize.MOTION_MAX_BORDER_COVERAGE
    assert not list((tmp_path / "work").glob("*.trf")), "the transforms file is removed"


@needs_ffmpeg
def test_a_steady_clip_is_left_as_shot_and_the_reason_recorded(tmp_path):
    src = _clip(tmp_path / "steady.mp4")
    out, record = stabilize.stabilise_clip(src, tmp_path / "work")
    assert out == src and record["applied"] is False
    assert "nothing to stabilise" in record["reason"]
    assert list((tmp_path / "work").iterdir()) == [], "the discarded output is removed"


def test_no_libvidstab_is_refused_before_any_encode(tmp_path):
    ran = []
    with pytest.raises(stabilize.StabilizeUnavailableError, match="libvidstab"):
        stabilize.stabilise_clip(
            tmp_path / "in.mp4", tmp_path / "w", capabilities=_caps("lut3d"),
            run=lambda *a, **k: ran.append(a),
        )  # fmt: skip
    assert ran == []


def test_a_failed_vidstab_encode_raises_and_leaves_nothing(tmp_path):
    def run(argv, **kw):
        if argv[0] == "ffprobe":
            return subprocess.CompletedProcess(argv, 0, '{"streams": [{}]}', "")
        if "-f" in argv:  # pass 1
            return subprocess.CompletedProcess(argv, 0, "", "")
        Path(argv[-1]).write_bytes(b"half a file")
        return subprocess.CompletedProcess(argv, 1, "", "transform broke")

    with pytest.raises(RuntimeError, match="transform broke"):
        stabilize.stabilise_clip(tmp_path / "in.mp4", tmp_path / "w", capabilities=ALL, run=run)
    assert list((tmp_path / "w").iterdir()) == []


# --- grade -------------------------------------------------------------------


@needs_ffmpeg
def test_a_dull_clip_gets_the_measured_grade(tmp_path):
    src = _clip(tmp_path / "dull.mp4", dull=True)
    out, record = clip_grade.grade_clip(src, tmp_path / "work")
    assert out != src and out.is_file()
    assert record["applied"] is True and record["frames"] >= 1
    assert record["params"]["contrast_curve"] >= 0
    assert _luma(out).std() > _luma(src).std(), "more contrast than the dull clip"
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=color_range", "-of", "json", str(out)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert json.loads(probe.stdout)["streams"][0]["color_range"] == "tv"
    assert not list((tmp_path / "work").glob("**/*.cube")), "the baked LUT is removed"


def _probe_run(stream: dict, duration="4.0"):
    def run(argv, **kw):
        body = json.dumps({"streams": [stream], "format": {"duration": duration}})
        return subprocess.CompletedProcess(argv, 0, body, "")

    return run


@pytest.mark.parametrize(
    "stream", [{"color_transfer": "arib-std-b67"}, {"color_primaries": "bt2020"}]
)
def test_an_hdr_clip_is_not_graded_and_says_why(tmp_path, stream):
    src = tmp_path / "hdr.mp4"
    out, record = clip_grade.grade_clip(src, tmp_path / "w", run=_probe_run(stream))
    assert out == src and record["applied"] is False and "HDR clip" in record["reason"]


def test_a_clip_with_no_frames_to_measure_fails_naming_it(tmp_path):
    src = tmp_path / "IMG_0042.mp4"
    with pytest.raises(clip_grade.ClipGradeError, match="IMG_0042.mp4.*no frames"):
        clip_grade.grade_clip(
            src, tmp_path / "w", run=_probe_run({"width": 1080}), sample=lambda *a, **k: []
        )


def test_a_clip_with_no_duration_or_no_probe_fails_naming_it(tmp_path):
    src = tmp_path / "IMG_7.mp4"
    with pytest.raises(clip_grade.ClipGradeError, match="IMG_7.mp4.*no duration"):
        clip_grade.grade_clip(src, tmp_path / "w", run=_probe_run({}, duration="0"))

    def broken(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, "", "moov atom not found")

    with pytest.raises(clip_grade.ClipGradeError, match="IMG_7.mp4.*moov atom"):
        clip_grade.grade_clip(src, tmp_path / "w", run=broken)


def test_an_identity_grade_is_not_encoded(tmp_path, monkeypatch):
    from gomoveshift.pipeline import color_filters

    monkeypatch.setattr(color_filters, "build_filter_chain", lambda *a, **k: "null")
    grey = np.full((90, 160, 3), 128, np.uint8)
    src = tmp_path / "flat.mp4"
    out, record = clip_grade.grade_clip(
        src, tmp_path / "w", run=_probe_run({"width": 160}), sample=lambda *a, **k: [grey]
    )
    assert out == src and record["applied"] is False and "identity" in record["reason"]


def test_a_failed_grade_encode_raises_and_leaves_nothing(tmp_path):
    grey = (np.random.default_rng(0).random((90, 160, 3)) * 120 + 60).astype(np.uint8)

    def run(argv, **kw):
        if argv[0] == "ffprobe":
            return _probe_run({"width": 160})(argv)
        return subprocess.CompletedProcess(argv, 1, "", "lut3d broke")

    with pytest.raises(clip_grade.ClipGradeError, match="lut3d broke"):
        clip_grade.grade_clip(
            tmp_path / "c.mp4", tmp_path / "w", run=run, sample=lambda *a, **k: [grey]
        )
    assert list((tmp_path / "w").iterdir()) == []


# --- the two steps together, before the privacy render ---------------------------


def test_prepare_stabilises_then_grades_and_tidies_the_middle_file(tmp_path, monkeypatch):
    order = []

    def stabilise(source, work):
        order.append(("stabilise", Path(source).name))
        steady = Path(work) / "steady.mp4"
        steady.write_bytes(b"steady")
        return steady, {"applied": True}

    def grade(source, work):
        order.append(("grade", Path(source).name))
        graded = Path(work) / "graded.mp4"
        graded.write_bytes(b"graded")
        return graded, {"applied": True}

    monkeypatch.setattr(day_reels, "stabilise_phone_clip", stabilise)
    monkeypatch.setattr(day_reels, "grade_phone_clip", grade)
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"shot")
    out, record = day_reels.prepare_phone_clip(src, tmp_path / "work")
    assert order == [("stabilise", "clip.mp4"), ("grade", "steady.mp4")]
    assert out.read_bytes() == b"graded" and not (tmp_path / "work" / "steady.mp4").exists()
    assert record == {"stabilise": {"applied": True}, "grade": {"applied": True}}
    assert src.read_bytes() == b"shot", "the original is never touched"


@needs_ffmpeg
def test_prepare_on_a_real_shaky_clip(tmp_path):
    src = _clip(tmp_path / "phone.mp4", jitter=6)
    out, record = day_reels.prepare_phone_clip(src, tmp_path / "work")
    assert record["stabilise"]["applied"] and record["grade"]["applied"]
    assert out.name == "phone.stabilised.graded.mp4"
    assert [p.name for p in (tmp_path / "work").iterdir()] == [out.name]


def test_both_steps_fail_open_and_say_why(tmp_path, monkeypatch):
    """A step that can't run here (no libvidstab) or fails passes the clip on as it got
    it, and the outcome line says so; a reel is never held for its picture."""

    def no_vidstab(source, work):
        raise stabilize.StabilizeUnavailableError(stabilize.VIDSTAB_MISSING_REASON)

    def grade_broke(source, work):
        raise clip_grade.ClipGradeError(f"{Path(source).name}: lut3d broke")

    monkeypatch.setattr(day_reels, "stabilise_phone_clip", no_vidstab)
    monkeypatch.setattr(day_reels, "grade_phone_clip", grade_broke)
    src = tmp_path / "clip.mp4"
    src.write_bytes(b"shot")
    out, record = day_reels.prepare_phone_clip(src, tmp_path / "work")
    assert out == src and out.read_bytes() == b"shot"
    assert record["stabilise"]["applied"] is False and record["grade"]["applied"] is False
    assert record["stabilise"]["reason"].startswith("not stabilised:")
    assert "libvidstab" in record["stabilise"]["reason"]
    assert record["grade"]["reason"] == "not graded: clip.mp4: lut3d broke"
    note = day_reels.picture_note({"picture": record})
    assert "not stabilised:" in note and "libvidstab" in note and "not graded:" in note


def test_a_measured_choice_not_to_stabilise_is_not_an_outcome_note():
    record = {"stabilise": {"applied": False, "reason": "nothing to stabilise"},
              "grade": {"applied": True, "reason": ""}}  # fmt: skip
    assert day_reels.picture_note({"picture": record}) == ""
    assert day_reels.picture_note({}) == ""
    assert day_reels.picture_note({"picture": {"failed": "boom"}}) == (
        "phone clip used as shot: boom"
    )


def _ffmpeg_without_vidstab(bin_dir: Path) -> None:
    """An ``ffmpeg`` first on PATH that is the real one, built without libvidstab:
    its ``-filters`` list has no vidstab filter, so nothing can call one."""
    real = shutil.which("ffmpeg")
    bin_dir.mkdir()
    fake = bin_dir / "ffmpeg"
    fake.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-filters" ]; then\n'
        f'  "{real}" -hide_banner -filters | grep -v vidstab\n'
        "  exit 0\n"
        "fi\n"
        f'exec "{real}" "$@"\n'
    )
    fake.chmod(0o755)


@needs_ffmpeg
def test_an_ffmpeg_without_libvidstab_still_grades_the_shaky_clip(tmp_path, monkeypatch):
    _ffmpeg_without_vidstab(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    assert not stabilize.probe_ffmpeg_filters().has_vidstab, "the fake hides vidstab"
    src = _clip(tmp_path / "phone.mp4", jitter=6)
    out, record = day_reels.prepare_phone_clip(src, tmp_path / "work")
    assert record["stabilise"]["applied"] is False
    assert "libvidstab" in record["stabilise"]["reason"]
    assert record["grade"]["applied"] is True and out.name == "phone.graded.mp4"
    assert [p.name for p in (tmp_path / "work").iterdir()] == [out.name]


# --- caught before posting day -------------------------------------------------------


def test_preflight_names_what_this_ffmpeg_lacks():
    preflight.check_day_reel_filters(ALL)
    with pytest.raises(RuntimeError, match="vidstabdetect, vidstabtransform.*libvidstab"):
        preflight.check_day_reel_filters(_caps("lut3d"))
    with pytest.raises(RuntimeError, match="lacks lut3d$"):
        preflight.check_day_reel_filters(_caps("vidstabdetect", "vidstabtransform"))


def test_doctor_warns_a_host_that_cannot_stabilise_phone_clips():
    """A WARN, not a FAIL: both steps fail open, so such a host still posts."""

    def missing():
        raise RuntimeError("day reel phone clips cannot be stabilised and graded: no vidstab")

    def no_ffmpeg():
        raise FileNotFoundError("ffmpeg")

    bad = doctor.check_day_reel_picture(missing)
    assert (bad.name, bad.status) == ("day_reel_picture", doctor.WARN)
    assert "no vidstab" in bad.detail and "posted as shot" in bad.detail
    assert doctor.check_day_reel_picture(no_ffmpeg).status == doctor.WARN
    assert doctor.check_day_reel_picture(lambda: None).status == doctor.OK


@needs_ffmpeg
def test_this_hosts_ffmpeg_passes_the_preflight():
    """CI's pinned ffmpeg (and any posting host) must be able to stabilise and grade."""
    preflight.check_day_reel_filters()
