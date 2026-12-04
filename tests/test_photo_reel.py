"""Photo reel: still analysis, the move planner, its gates, real renders.

The analysis and planner tests need neither ffmpeg nor a fixture -- that is the
point of keeping the taste out of the renderer. Only the render tests shell out.
"""

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from gomoveshift.pipeline.encoding_constants import (
    LONGFORM_COLOR_PRIMARIES,
    LONGFORM_COLOR_RANGE,
    LONGFORM_COLOR_TRC,
    LONGFORM_COLORSPACE,
)
from gomoveshift.pipeline.photos.reel import (
    REEL_FPS,
    REEL_MIN_SHARPNESS,
    REEL_SIZE,
    ReelError,
    Shot,
    StillAnalysis,
    Window,
    analyse_still,
    build_encode_cmd,
    crossfade_frames,
    plan_motion,
    plan_shots,
    reel_frame_count,
    render_reel,
)

SRC = (6000, 4000)
OUT = (1080, 1920)
ASPECT = OUT[0] / OUT[1]


def _still(subject_x=0.5, subject_y=0.55, sky=0.3, size=SRC, sharp=0.5):
    return StillAnalysis(size[0], size[1], subject_x, subject_y, sky, sharp)


def _landscape(subject_x, *, sky=True, h=900, w=1600, seed=0):
    """Flat sky over textured land with one bright, coloured subject."""
    rng = np.random.default_rng(seed)
    img = np.empty((h, w, 3), np.uint8)
    img[:] = (150, 110, 70)
    land = rng.integers(0, 60, (h, w, 1), dtype=np.uint8)
    img = np.clip(img.astype(np.int16) + land - 30, 0, 255).astype(np.uint8)
    if sky:
        img[: int(0.35 * h)] = (200, 205, 210)
    cx, cy = int(subject_x * w), int(0.55 * h)
    cv2.circle(img, (cx, cy), h // 10, (240, 30, 30), -1)
    return img


@pytest.mark.parametrize("source", [SRC, (3000, 4500), (900, 4000)])
def test_every_rect_carries_the_output_aspect_and_fits_the_source(source):
    """Aspect and bounds hold for every move on a landscape, a portrait and a
    source narrower than 9:16."""
    src_w, src_h = source
    shots = plan_shots([_still(0.2, size=source), _still(0.8, size=source), _still(size=source)])
    for shot in shots:
        for r in plan_motion(source, shot, OUT, 10):
            assert r.width == r.height * ASPECT
            assert 0.0 <= r.x and r.x + r.width <= src_w + 1e-6
            assert 0.0 <= r.y and r.y + r.height <= src_h + 1e-6


def test_analysis_finds_the_subject_and_the_sky_line():
    for x in (0.25, 0.75):
        a = analyse_still(_landscape(x))
        assert abs(a.subject_x - x) < 0.1, a
        assert 0.25 < a.sky_line < 0.45, a
    assert analyse_still(_landscape(0.5, sky=False)).sky_line == 0.0


def test_sharpness_separates_a_sharp_still_from_a_soft_one():
    """The gate's floor sits between the two: texture measures sharp, the same
    frame blurred by 1.5 px measures soft."""
    sharp = _landscape(0.5)
    soft = cv2.GaussianBlur(sharp, (0, 0), 1.5 * sharp.shape[1] / 1024)
    assert analyse_still(sharp).sharpness > REEL_MIN_SHARPNESS
    assert analyse_still(soft).sharpness < REEL_MIN_SHARPNESS


def test_no_move_repeats_and_the_reel_varies():
    """The old reel alternated push/pull and left/right on every still. Now a
    move never follows itself and a reel of seven uses at least three moves."""
    xs = [0.2, 0.8, 0.25, 0.75, 0.3, 0.7, 0.5]
    moves = [s.move for s in plan_shots([_still(x) for x in xs])]
    assert all(a != b for a, b in zip(moves, moves[1:])), moves
    assert len(set(moves)) >= 3, moves


def test_drift_travels_across_the_scene_and_lands_on_the_subject():
    drift = plan_shots([_still(0.5), _still(0.8, sky=0.0), _still(0.5)])[1]
    assert drift.move == "drift"
    assert drift.end.cx > drift.start.cx  # comes in from the left, ends on the right
    assert abs(drift.end.cx - 0.8) < 0.1


def test_reel_opens_on_an_entrance_and_closes_on_a_reveal():
    shots = plan_shots([_still(x) for x in (0.5, 0.3, 0.7, 0.5)])
    assert shots[0].move in ("rise", "drift", "push")
    assert shots[-1].move == "pull"
    assert shots[-1].end.zoom < shots[-1].start.zoom


def test_rise_needs_a_sky_line_and_climbs_to_the_horizon():
    rise = plan_shots([_still(0.5, sky=0.3)])[0]
    assert rise.move == "rise"
    assert rise.end.cy < rise.start.cy
    assert all(s.move != "rise" for s in plan_shots([_still(0.5, sky=0.0)] * 3))


def test_focus_overrides_the_analysed_subject():
    auto = plan_shots([_still(0.5), _still(0.2)])[1]
    forced = plan_shots([_still(0.5), _still(0.2)], focus={1: (0.8, 0.5)})[1]
    assert abs(auto.end.cx - 0.2) < 0.15
    assert abs(forced.end.cx - 0.8) < 0.15


def test_durations_vary_with_the_move():
    shots = plan_shots([_still(x) for x in (0.5, 0.2, 0.8, 0.5)], seconds=3.0)
    assert len({round(s.duration, 2) for s in shots}) >= 2
    assert shots[-1].duration >= 3.0 * 1.25


def test_a_small_source_is_never_zoomed_past_its_pixels():
    small = (1600, 900)  # 900 px tall: zoom 1.0 already upscales a 1920 frame
    for shot in plan_shots([_still(x, size=small) for x in (0.2, 0.8, 0.5)]):
        assert shot.start.zoom <= 1.0 + 1e-9 and shot.end.zoom <= 1.0 + 1e-9


def test_motion_starts_and_ends_on_the_planned_windows():
    shot = Shot("push", Window(0.5, 0.5, 1.0), Window(0.6, 0.6, 1.2), 2.0)
    rects = plan_motion(SRC, shot, OUT, 10)
    assert rects[0].height == pytest.approx(4000.0)
    assert rects[-1].height == pytest.approx(4000.0 / 1.2)
    assert rects[-1].x + rects[-1].width / 2 == pytest.approx(0.6 * 6000)
    # The move keeps travelling at both ends (no dead stop for a dissolve to show).
    assert rects[1].height < rects[0].height and rects[-1].height < rects[-2].height


def test_frame_count_and_dissolves_follow_the_shots():
    one = Shot("hold", Window(0.5, 0.5, 1.0), Window(0.5, 0.5, 1.0), 3.0)
    assert len(plan_motion(SRC, one, OUT, 30)) == 90
    assert len(plan_motion(SRC, one._replace(duration=0.01), OUT, 30)) == 2
    assert crossfade_frames([one], 30) == 0
    assert crossfade_frames([one, one], 30) == 15
    assert reel_frame_count([one, one], 30) == 165


def test_planned_motion_is_deterministic():
    stills = [_still(x) for x in (0.3, 0.7, 0.5)]
    assert plan_shots(stills) == plan_shots(stills)


def test_reel_refuses_a_soft_still_unless_allowed(tmp_path):
    soft = tmp_path / "soft.png"
    sharp = _landscape(0.5, h=2400, w=3600)
    cv2.imwrite(str(soft), cv2.GaussianBlur(sharp, (0, 0), 6)[..., ::-1])
    with pytest.raises(ReelError, match="soft.png is soft"):
        render_reel([soft], tmp_path / "out.mp4")


def test_reel_refuses_an_undersized_still(tmp_path):
    tiny = tmp_path / "tiny.png"
    cv2.imwrite(str(tiny), _landscape(0.5, h=600, w=900)[..., ::-1])
    with pytest.raises(ReelError, match="tiny.png is too small"):
        render_reel([tiny], tmp_path / "out.mp4")


def test_reel_refuses_bad_inputs_before_decoding_anything(tmp_path):
    still = tmp_path / "a.jpg"
    cv2.imwrite(str(still), np.zeros((40, 60, 3), np.uint8))
    with pytest.raises(ReelError, match="at least one"):
        render_reel([], tmp_path / "out.mp4")
    with pytest.raises(ReelError, match="unreadable"):
        render_reel([still, tmp_path / "gone.jpg"], tmp_path / "out.mp4")
    with pytest.raises(ReelError, match="writable"):
        render_reel([still], tmp_path / "nope" / "out.mp4")


def test_encode_cmd_states_the_rgb_to_yuv_range_and_stamps_it():
    """The reel feeds ffmpeg true full-range rgb24, so the RGB->YUV hop is the one
    conversion whose range convention must be *stated* rather than inherited from
    swscale's defaults — and the stream must be tagged to match what was written."""
    cmd = build_encode_cmd(Path("/tmp/reel.mp4"), REEL_FPS, REEL_SIZE)
    assert "-vf" in cmd, "the RGB->YUV conversion must be an explicit filter"
    vf = cmd[cmd.index("-vf") + 1]
    assert "in_range=full" in vf, f"source rgb24 is full-range: {vf!r}"
    assert "out_range=tv" in vf, f"output must be limited-range, explicitly: {vf!r}"
    assert "out_color_matrix=bt709" in vf, f"matrix must be stated: {vf!r}"
    for flag, value in (
        ("-color_range", LONGFORM_COLOR_RANGE),
        ("-colorspace", LONGFORM_COLORSPACE),
        ("-color_primaries", LONGFORM_COLOR_PRIMARIES),
        ("-color_trc", LONGFORM_COLOR_TRC),
    ):
        assert flag in cmd, f"{flag} is not stamped on the reel encode"
        assert cmd[cmd.index(flag) + 1] == value


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_render_actually_converts_to_the_range_it_tags(tmp_path):
    """Verify the conversion, not just the tag: a black/white still must come out
    coded 16-235. A tag that disagrees with the pixels is worse than no tag."""
    still = tmp_path / "split.png"
    # White rims: the developed still crops a black border, so black must be inside.
    frame = np.full((2000, 1000, 3), 255, np.uint8)
    frame[500:1500, 100:900, :] = 0
    cv2.imwrite(str(still), frame)

    out = render_reel([still], tmp_path / "reel.mp4", seconds=0.4, fps=10, allow_low_quality=True)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=color_range,color_space,color_primaries,color_transfer",
         "-of", "csv=p=0", str(out)],
        capture_output=True, text=True,
    )  # fmt: skip
    assert probe.stdout.strip() == "tv,bt709,bt709,bt709"

    # Decode the coded Y plane with no conversion (the stream already IS yuv420p),
    # so these are the numbers libx264 was handed.
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(out), "-frames:v", "1",
         "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"],
        capture_output=True,
    )  # fmt: skip
    luma = np.frombuffer(raw.stdout[: 1080 * 1920], dtype=np.uint8)
    lo, hi = np.percentile(luma, 1), np.percentile(luma, 99)
    assert lo > 8, f"black crushed below the limited-range floor (full-range write?): {lo}"
    assert hi < 247, f"white pushed above the limited-range ceiling: {hi}"
    assert lo < 40 and hi > 210, f"degenerate frame, not a black/white split: {lo}/{hi}"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_render_writes_a_deterministic_vertical_mp4(tmp_path):
    """Two runs over the same stills give a byte-identical container here, so
    determinism is asserted at that level rather than on decoded frames."""
    stills = []
    for i in range(2):
        path = tmp_path / f"still_{i}.jpg"
        frame = np.tile(np.arange(600, dtype=np.uint8).reshape(1, 600, 1), (400, 1, 3))
        cv2.imwrite(str(path), frame + i)
        stills.append(path)

    plans = []
    outs = [
        render_reel(
            stills,
            tmp_path / f"reel_{i}.mp4",
            seconds=0.4,
            fps=10,
            allow_low_quality=True,
            on_plan=plans.append,
        )
        for i in range(2)
    ]
    frames = reel_frame_count([shot for _p, _a, shot in plans[0]], 10)
    args = "-v error -select_streams v:0 -show_entries stream=width,height,nb_frames -of csv=p=0"
    probe = subprocess.run(["ffprobe", *args.split(), str(outs[0])], capture_output=True, text=True)
    assert probe.stdout.strip() == f"1080,1920,{frames}"
    assert outs[0].read_bytes() == outs[1].read_bytes()


def test_reel_and_still_card_share_developed_frame(tmp_path, monkeypatch):
    """The reel takes its pixels from ``hud._load_still`` -- the one graded,
    cached still the route-story cards and inserts use -- not a private decode."""
    from PIL import Image

    from gomoveshift.pipeline import inserts
    from gomoveshift.pipeline.photos import reel
    from gomoveshift.pipeline.route_story import hud

    developed = Image.new("RGB", (400, 300), (10, 200, 30))
    loads = []

    def fake_load(path, *, source="developed"):
        loads.append(Path(path))
        return developed

    monkeypatch.setattr(hud, "_load_still", fake_load)
    monkeypatch.setattr(
        reel, "decode", lambda *_a, **_k: pytest.fail("reel decoded itself"), raising=False
    )

    class _Sink:
        def __init__(self):
            self.data = bytearray()

        def write(self, b):
            self.data += b

        def close(self):
            pass

    class _Proc:
        def __init__(self, cmd, stdin=None, stderr=None):
            self.stdin = _Sink()
            procs.append(self)
            Path(cmd[-1]).write_bytes(b"x")

        def wait(self, timeout=None):
            return 0

    procs = []
    monkeypatch.setattr(reel.subprocess, "Popen", _Proc)
    still = tmp_path / "a.jpg"
    still.write_bytes(b"x")
    reel.render_reel(
        [still], tmp_path / "o.mp4", seconds=0.2, fps=10, size=(90, 160), allow_low_quality=True
    )

    assert loads == [still, still]  # once to analyse, once to render
    first = np.frombuffer(bytes(procs[0].stdin.data[: 90 * 160 * 3]), np.uint8)
    assert set(first.reshape(-1, 3)[0]) == {10, 200, 30}
    assert inserts._load_still_default(still) is developed


def _gradient_jpeg(path, *, orientation=None, icc=None):
    from PIL import Image

    ramp = np.linspace(40, 215, 600, dtype=np.uint8)
    frame = np.stack([np.tile(ramp, (300, 1))] * 3, axis=2)
    exif = Image.Exif()
    if orientation:
        exif[274] = orientation
    kwargs = {"exif": exif}
    if icc is not None:
        kwargs["icc_profile"] = icc
    Image.fromarray(frame).save(path, "JPEG", **kwargs)


def test_shared_developed_still_is_upright_for_exif_oriented_photos(tmp_path):
    """Every consumer of the shared loader gets the decode()'s orientation: a
    phone photo tagged Orientation=6 comes out portrait, not sideways."""
    from gomoveshift.pipeline.route_story import hud

    still = tmp_path / "phone.jpg"
    _gradient_jpeg(still, orientation=6)

    graded = hud._grade_still_from_file(still, "developed")

    assert graded.height > graded.width


def test_shared_developed_still_refuses_an_unusable_icc_profile(tmp_path):
    """...and its ICC gate: a profile ImageCms cannot convert is refused, never
    passed through as sRGB numbers."""
    from gomoveshift.pipeline.photos.develop import UnusableColorProfileError
    from gomoveshift.pipeline.route_story import hud

    still = tmp_path / "bad.jpg"
    _gradient_jpeg(still, icc=b"not an icc profile")

    with pytest.raises(UnusableColorProfileError):
        hud._grade_still_from_file(still, "developed")


def test_route_story_card_renders_an_exif_rotated_still_upright(tmp_path, monkeypatch):
    """The route-story card path takes its still from the shared loader, so a
    phone photo tagged Orientation=6 reaches the card portrait, not sideways."""
    from gomoveshift.pipeline.route_story import assembly

    still = tmp_path / "phone.jpg"
    _gradient_jpeg(still, orientation=6)
    seen = []

    def capture(card_still, width, height, progress):
        seen.append(card_still)
        return card_still.resize((width, height))

    monkeypatch.setattr(assembly, "still_card_frame", capture)
    monkeypatch.setattr(assembly, "_save_frame", lambda *_a, **_k: None)

    assembly._append_photo(tmp_path, 0, SimpleNamespace(source=still), 2, 0.5, 90, 160, mapped=True)

    assert seen and seen[0].height > seen[0].width


def test_insert_engine_still_loader_keeps_webp_upright(tmp_path):
    """.webp is an accepted insert still suffix: it must still load, with its
    EXIF orientation applied, through the shared loader."""
    from PIL import Image

    from gomoveshift.pipeline import inserts

    assert ".webp" in inserts.STILL_SUFFIXES
    ramp = np.linspace(40, 215, 600, dtype=np.uint8)
    frame = np.stack([np.tile(ramp, (300, 1))] * 3, axis=2)
    exif = Image.Exif()
    exif[274] = 6
    still = tmp_path / "phone.webp"
    Image.fromarray(frame).save(still, "WEBP", exif=exif)

    loaded = inserts._load_still_default(still)

    assert loaded.height > loaded.width


def test_shared_loader_refuses_an_unusable_icc_profile_on_a_webp(tmp_path):
    """A suffix outside develop.SUPPORTED_EXTENSIONS (an insert's .webp) takes the
    Pillow branch of the loader; it must hold the same ICC gate, not pass raw numbers."""
    from PIL import Image

    from gomoveshift.pipeline.photos.develop import UnusableColorProfileError
    from gomoveshift.pipeline.route_story import hud

    ramp = np.linspace(40, 215, 600, dtype=np.uint8)
    frame = np.stack([np.tile(ramp, (300, 1))] * 3, axis=2)
    still = tmp_path / "bad.webp"
    Image.fromarray(frame).save(still, "WEBP", icc_profile=b"not an icc profile")

    with pytest.raises(UnusableColorProfileError):
        hud._grade_still_from_file(still, "developed")
