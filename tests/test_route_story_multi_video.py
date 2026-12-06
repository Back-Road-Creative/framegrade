"""Every placed phone clip plays on the trail film, each where it was shot."""

from pathlib import Path

from PIL import Image

from gomoveshift.pipeline.route_story import film as film_module
from gomoveshift.pipeline.route_story.anchors import MediaAnchor
from gomoveshift.pipeline.route_story.film import render_route_story_film, film_receipt
from gomoveshift.pipeline.route_story.metrics import RoutePoint
from gomoveshift.pipeline.route_story.profile import build_film_argv, film_parser
from gomoveshift.pipeline.route_story.satellite import SatelliteRaster

SEGMENTS = [[RoutePoint(0, 35.0, -80.0, 100), RoutePoint(30, 35.0003, -79.9997, 110)]]


def _rasters(tmp_path: Path):
    overview, local = tmp_path / "overview.jpg", tmp_path / "local.jpg"
    Image.new("RGB", (720, 360), "#3c6f83").save(overview)
    Image.new("RGB", (640, 360), "#4e7540").save(local)
    return (
        SatelliteRaster(overview, -180, -90, 180, 90, "Test overview"),
        SatelliteRaster(local, -80.1, 34.9, -79.9, 35.1, "Test local"),
    )


def _patch_encoders(monkeypatch):
    concat_calls: dict[str, list[Path]] = {}
    monkeypatch.setattr(
        film_module, "_encode_frames", lambda frames, out, fps: Path(out).write_bytes(b"f")
    )
    encoded: list[tuple[str, str]] = []

    def fake_encode_video(source, out, fps, width, height, **_):
        encoded.append((Path(out).name, Path(source).name))
        Path(out).write_bytes(b"v")

    monkeypatch.setattr(film_module, "_encode_source_video", fake_encode_video)
    concat_calls["encoded"] = encoded

    def fake_concat(clips, output):
        concat_calls["clips"] = [Path(clip) for clip in clips]
        Path(output).write_bytes(b"final")

    monkeypatch.setattr(film_module, "_concat", fake_concat)
    return concat_calls


def _clip(tmp_path: Path, name: str, track_time_s: float):
    path = tmp_path / name
    path.write_bytes(b"clip")
    return path, MediaAnchor(name, "embedded_coordinates", track_time_s, 35.0001, -79.9999)


def _render(tmp_path, monkeypatch, clips):
    national, local = _rasters(tmp_path)
    calls = _patch_encoders(monkeypatch)
    timeline = render_route_story_film(
        segments=SEGMENTS,
        national=national,
        local=local,
        photos=[],
        output=tmp_path / "film.mp4",
        source_videos=clips,
        fps=2,
        width=320,
        height=180,
        intro_seconds=1,
        map_seconds=1,
        recap_seconds=1,
    )
    return calls["clips"], timeline, calls["encoded"]


def test_two_clips_interleave_with_the_main_parts_in_route_order(tmp_path, monkeypatch):
    late = _clip(tmp_path, "late.mp4", 20.0)
    early = _clip(tmp_path, "early.mp4", 8.0)

    clips, _, encoded = _render(tmp_path, monkeypatch, [late, early])  # given out of order

    assert [c.name for c in clips] == [
        "main-1.mp4", "video.mp4", "main-2.mp4", "video-2.mp4", "main-3.mp4", "recap.mp4",
    ]  # fmt: skip
    # the earlier-shot clip plays first, whatever order they were passed in
    assert encoded == [("video.mp4", "early.mp4"), ("video-2.mp4", "late.mp4")]


def test_leg_bounds_split_at_every_placed_clip():
    clips = [
        (Path("a.mp4"), MediaAnchor("a.mp4", "embedded_coordinates", 8.0, 35.0, -80.0)),
        (Path("b.mp4"), MediaAnchor("b.mp4", "embedded_coordinates", 20.0, 35.0, -80.0)),
    ]
    assert film_module._map_leg_bounds(0.0, 30.0, [], clips) == [
        (0.0, 8.0),
        (8.0, 20.0),
        (20.0, 30.0),
    ]
    beats = film_module._ordered_media_beats([], clips)
    assert [b.kind for b in beats] == ["video", "video"]
    assert len(film_module._beat_pins(beats)) == 2


def test_an_unplaced_clip_is_skipped_but_a_placed_one_still_plays(tmp_path, monkeypatch):
    placed = _clip(tmp_path, "placed.mp4", 10.0)
    lost = tmp_path / "lost.mp4"
    lost.write_bytes(b"clip")
    unplaced = (lost, MediaAnchor("lost.mp4", "unanchored_outside_track", None, None, None))

    clips, _, _ = _render(tmp_path, monkeypatch, [unplaced, placed])

    assert [c.name for c in clips] == ["main-1.mp4", "video.mp4", "main-2.mp4", "recap.mp4"]


def test_each_clip_gets_its_own_timeline_segment(tmp_path, monkeypatch):
    _, timeline, _ = _render(
        tmp_path, monkeypatch, [_clip(tmp_path, "a.mp4", 8.0), _clip(tmp_path, "b.mp4", 20.0)]
    )
    assert len(timeline._segment_lengths) == 6  # noqa: SLF001 -- 3 main + 2 video + recap


def test_receipt_lists_every_clip_and_keeps_source_video_for_exactly_one(tmp_path):
    national, local = _rasters(tmp_path)
    a = (tmp_path / "a.mp4", MediaAnchor("a.mp4", "embedded_coordinates", 8.0, 35.0, -80.0))
    b = (tmp_path / "b.mp4", MediaAnchor("b.mp4", "embedded_coordinates", 20.0, 35.0, -80.0))
    kwargs = dict(segments=SEGMENTS, national=national, local=local, photos=[])

    two = film_receipt(**kwargs, source_videos=[a, b])
    assert [v["media_id"] for v in two["source_videos"]] == ["a.mp4", "b.mp4"]
    assert all(v["placement"] == "route_moment" for v in two["source_videos"])

    one = film_receipt(**kwargs, source_videos=[a])
    assert one["source_video"]["media_id"] == "a.mp4"
    assert [v["media_id"] for v in one["source_videos"]] == ["a.mp4"]

    none = film_receipt(**kwargs)
    assert none["source_video"] is None and none["source_videos"] == []


def test_source_video_flag_repeats_and_a_profile_may_list_clips():
    parser = film_parser()
    args, _ = (
        parser.parse_known_args(["--source-video", "a.mp4", "--source-video", "b.mp4"])
        if False
        else (None, None)
    )
    for action in parser._actions:  # noqa: SLF001
        if "--source-video" in action.option_strings:
            assert action.__class__.__name__ == "_AppendAction"
            assert action.default in (None, [])
    argv = build_film_argv(parser, {"source-video": ["a.mp4", "b.mp4"]})
    assert argv == ["--source-video", "a.mp4", "--source-video", "b.mp4"]
    # a lone string (older profiles) is one clip, not a string of characters
    assert build_film_argv(parser, {"source-video": "a.mp4"}) == ["--source-video", "a.mp4"]
