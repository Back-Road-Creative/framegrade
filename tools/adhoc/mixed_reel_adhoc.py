"""Ad hoc mixed reel (owner-approved one-off for Day 21, 2026-12-06): the day's phone
clips joined whole, in time order, with the best photo of each spot shown between
them. The pipeline version (journal-day / day-reels) replaces this from Day 22.

Three steps, each run on the PC with the installed gomoveshift's Python:

  fetch   copy the day's clips, photos and GPX from a Drive folder (read-only sign-in)
  plan    measure clips (ffprobe), enhance + score photos, pick one per spot, plan each
          photo group's moves, measure the named clip's speed; writes plan.json and
          prints the picks and the total length. Nothing is rendered.
  render  render ONLY from plan.json (no re-planning): photo groups, clips (HDR to SDR,
          9:16, slowed where planned), joined; the frame count is checked against the plan.

The result has no text on it: day-reels burns the Day N card, place, quote and
gomoveshift.com once, stabilises and grades it, and queues it for the owner's review
(journal-day --reel-video <out>/mixed.mp4).
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

FPS = 30
SIZE = (1080, 1920)
STILL_SECONDS = 2.0  # each photo: 2.0 s, 0.5 s crossfade inside a group -> ~1.5 s alone
SPOT_GAP_S = 90  # photos more than this apart are different spots
MAX_PER_GAP = 4  # at most this many photos between two clips (best scores kept)
SLOW_MIN, SLOW_MAX = 1.5, 2.0  # a clip the owner named as too fast: 1.5x..2x slower
TARGET_VISIBLE_WIDTHS_PER_S = 0.25  # scenery crosses the 9:16 frame in >= 4 s
STORY_MAX_S = 60.0  # Facebook Page video story limit (meta_story_clients)
FIT_MIN_CLIP_S = 6.0  # a trimmed clip keeps at least this much
HDR_TRC = {"smpte2084", "arib-std-b67"}
HDR_CHAIN = (
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=limited,format=yuv420p"
)
VIDEO_SUFFIXES = (".mp4", ".mov")
PHOTO_SUFFIXES = (".jpg", ".jpeg")


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, capture_output=True, text=True, **kw)  # noqa: S603 -- fixed ffmpeg/ffprobe argv


def probe(path: Path) -> dict:
    doc = json.loads(
        run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
             "-show_streams", str(path)]).stdout
    )  # fmt: skip
    video = next(s for s in doc["streams"] if s["codec_type"] == "video")
    rotation = 0
    for side in video.get("side_data_list", []) or []:
        if "rotation" in side:
            rotation = int(round(float(side["rotation"])))
    w, h = int(video["width"]), int(video["height"])
    if abs(rotation) % 180 == 90:
        w, h = h, w
    num, den = (int(x) for x in video.get("avg_frame_rate", "30/1").split("/"))
    return {
        "duration": float(doc["format"]["duration"]),
        "width": w,
        "height": h,
        "fps": num / den if den else 30.0,
        "transfer": video.get("color_transfer", ""),
        "audio": any(s["codec_type"] == "audio" for s in doc["streams"]),
    }


def stamp(path: Path):
    from gomoveshift.journal_day import photos as ph

    return ph.time_from_name(path)


def measure_speed(path: Path, info: dict) -> float:
    """How fast the scenery moves: the larger of the frame's global shift (phase
    correlation: a pan) and the 75th percentile of optical flow on textured pixels (the periphery of a forward drive, the whole frame of a side view), median
    over samples every 15 frames, in widths of the 9:16 frame the viewer sees per second."""
    import cv2
    import numpy as np

    width = 320
    height = int(round(info["height"] * width / info["width"] / 2) * 2)
    proc = subprocess.Popen(  # noqa: S603 -- fixed ffmpeg argv
        [  # noqa: S607 -- ffmpeg from PATH, as the pipeline runs it
            "ffmpeg", "-v", "error", "-i", str(path), "-vf",
            f"scale={width}:{height},format=gray", "-f", "rawvideo", "-",
        ],
        stdout=subprocess.PIPE,
    )  # fmt: skip
    size, prev, index, mags = width * height, None, 0, []
    while True:
        buf = proc.stdout.read(size)
        if len(buf) < size:
            break
        frame = np.frombuffer(buf, np.uint8).reshape(height, width)
        if prev is not None and index % 15 == 1:
            flow = cv2.calcOpticalFlowFarneback(prev, frame, None, 0.5, 3, 15, 3, 5, 1.2, 0)
            grad = np.hypot(cv2.Sobel(prev, cv2.CV_32F, 1, 0), cv2.Sobel(prev, cv2.CV_32F, 0, 1))
            textured = grad > np.percentile(grad, 50)  # flat areas carry no motion signal
            local = float(np.percentile(np.hypot(flow[..., 0], flow[..., 1])[textured], 75))
            (dx, dy), _ = cv2.phaseCorrelate(prev.astype(np.float32), frame.astype(np.float32))
            mags.append(max(local, math.hypot(dx, dy)))  # a pan, or a forward drive's edges
        prev, index = frame, index + 1
    proc.wait()
    if not mags:
        return 0.0
    src_widths_per_s = float(np.median(mags)) / width * info["fps"]
    visible = min(1.0, (info["height"] * SIZE[0] / SIZE[1]) / info["width"])
    return src_widths_per_s / visible


def shake_series(path: Path, info: dict) -> list:
    """Per-frame shake: how much the frame's global shift (phase correlation, 160 px
    gray) jumps from one frame to the next. A smooth pan or drive scores low; a jolt or
    a hand wobble scores high. One value per source frame after the first two."""
    import cv2
    import numpy as np

    width = 160
    height = int(round(info["height"] * width / info["width"] / 2) * 2)
    proc = subprocess.Popen(  # noqa: S603 -- fixed ffmpeg argv
        [  # noqa: S607 -- ffmpeg from PATH, as the pipeline runs it
            "ffmpeg", "-v", "error", "-i", str(path), "-vf",
            f"scale={width}:{height},format=gray", "-f", "rawvideo", "-",
        ],
        stdout=subprocess.PIPE,
    )  # fmt: skip
    size, prev, last, shake = width * height, None, None, []
    while True:
        buf = proc.stdout.read(size)
        if len(buf) < size:
            break
        frame = np.frombuffer(buf, np.uint8).reshape(height, width).astype(np.float32)
        if prev is not None:
            (dx, dy), _ = cv2.phaseCorrelate(prev, frame)
            if last is not None:
                shake.append(math.hypot(dx - last[0], dy - last[1]))
            last = (dx, dy)
        prev = frame
    proc.wait()
    return shake


def steadiest_window(shake: list, fps: float, seconds: float, duration: float) -> float:
    """Start (s) of the `seconds`-long window with the least total shake."""
    n = int(round(seconds * fps))
    if not shake or n >= len(shake):
        return 0.0
    best, best_i, run_sum = None, 0, sum(shake[:n])
    for i in range(len(shake) - n + 1):
        if i:
            run_sum += shake[i + n - 1] - shake[i - 1]
        if best is None or run_sum < best - 1e-9:
            best, best_i = run_sum, i
    return round(min(best_i / fps, max(0.0, duration - seconds)), 3)


def _fit(clip_rows: list, media: Path, photo_frames: int, fit_s: float) -> list:
    """Trim the unslowed clips (slowed ones stay whole) so the reel is <= fit_s.
    Returns problems; sets trim_start/trim_seconds/frames on each trimmed row."""
    fixed = photo_frames + sum(c["frames"] for c in clip_rows if c["slow"] != 1.0)
    free = [c for c in clip_rows if c["slow"] == 1.0]
    budget = int(math.floor(fit_s * FPS)) - fixed
    have = sum(c["frames"] for c in free)
    if have <= budget:
        return []
    if not free or budget < len(free) * FIT_MIN_CLIP_S * FPS:
        return [f"cannot fit {fit_s:.0f} s: photos and slowed clips take {fixed / FPS:.1f} s "
                f"and each other clip keeps at least {FIT_MIN_CLIP_S:.0f} s"]  # fmt: skip
    for c in free:
        frames = max(int(FIT_MIN_CLIP_S * FPS), int(math.floor(budget * c["frames"] / have)))
        seconds = frames / FPS
        start = steadiest_window(shake_series(media / c["file"], c), c["fps"], seconds,
                                 c["duration"])  # fmt: skip
        c.update(trim_start=start, trim_seconds=round(seconds, 6), frames=frames)
    over = sum(c["frames"] for c in clip_rows) + photo_frames - int(math.floor(fit_s * FPS))
    if over > 0:  # rounding: take the last frames off the longest trimmed clip
        longest = max(free, key=lambda c: c["frames"])
        longest["frames"] -= over
        longest["trim_seconds"] = round(longest["frames"] / FPS, 6)
    return []


def _place_rows(media: Path, rows: list, time_zone: str) -> None:
    """Each clip's GPX fix at its start (local file-name time in ``time_zone``) and the
    county there, so the place line is approved on evidence. Never guessed: no fix
    within the day-reels window, or no geocoder, says so."""
    from datetime import timedelta

    from gomoveshift.journal_day import track as tk

    zone = tk.zone_named(time_zone)
    day_track, _ = tk.load_track(tk.gpx_files(media))
    for row in rows:
        row["place"] = "no GPX fix"
        if not day_track or zone is None:
            continue
        from datetime import datetime

        start = datetime.fromisoformat(row["start"]).replace(tzinfo=zone)
        hit = day_track.match(start + timedelta(seconds=row["duration"] / 2))
        if hit is None or hit.gap_s > 120:
            continue
        row["gps"] = {"lat": hit.lat, "lon": hit.lon, "gap_s": round(hit.gap_s, 1)}
        try:
            from gomoveshift.publishing.day_reels import _county_at

            found = _county_at(hit.lat, hit.lon)
            row["place"] = found.get("county") or found.get("state") or "county not found"
        except Exception as exc:  # the geocoder is evidence, never a guess
            row["place"] = f"county not read ({exc})"


def cmd_fetch(args) -> int:
    from gomoveshift.cli.handlers.journal_day import _readonly_drive

    drive = _readonly_drive(args.folder_id, "--folder-id", "copy the files by hand")
    dest = Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)
    wanted = VIDEO_SUFFIXES + PHOTO_SUFFIXES + (".gpx",)
    for entry in drive.list_tree(wanted, 1):
        target = dest / entry["name"]
        if target.exists() and target.stat().st_size == entry.get("size"):
            continue
        tmp = dest / f".dl-{entry['id']}"
        shutil.rmtree(tmp, ignore_errors=True)
        got = drive.download(entry["id"], tmp)
        shutil.move(str(got), target)
        shutil.rmtree(tmp, ignore_errors=True)
        print(f"fetched {entry['name']}")
    return 0


def _plan_group(photos, keep_dir: Path):
    """reel_plan for one group; a still the reel planner refuses is dropped, by name."""
    from gomoveshift.journal_day import photos as ph
    from gomoveshift.pipeline.photos.reel import ReelError
    from gomoveshift.pipeline.photos.reel_plan import make_plan

    photos, dropped = list(photos), []
    while photos:
        try:
            doc = make_plan(
                [p.path for p in photos], keep_dir, pixels=[ph.pixels(p) for p in photos],
                seconds=STILL_SECONDS, order_rule="capture time",
            )  # fmt: skip
            return doc, photos, dropped
        except ReelError as exc:
            bad = next((p for p in photos if p.id in str(exc)), None)
            if bad is None:
                raise
            dropped.append(f"{bad.id}: {exc}")
            photos.remove(bad)
    return None, [], dropped


def cmd_plan(args) -> int:
    from gomoveshift.journal_day import enhance as en
    from gomoveshift.journal_day import photos as ph
    from gomoveshift.pipeline.photos.reel_plan import write_plan

    media, out = Path(args.media), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    clips = sorted(
        (p for p in media.iterdir() if p.suffix.lower() in VIDEO_SUFFIXES and stamp(p)),
        key=stamp,
    )
    if not clips:
        print(f"ERROR: no clip named YYYYMMDD_HHMMSS in {media}")
        return 2
    filters = run(["ffmpeg", "-hide_banner", "-filters"]).stdout
    problems = []
    clip_rows = []
    for clip in clips:
        info = probe(clip)
        row = {"file": clip.name, "start": stamp(clip).isoformat(), **info, "slow": 1.0}
        if info["transfer"] in HDR_TRC and not all(
            f" {n} " in filters for n in ("zscale", "tonemap")
        ):
            problems.append(f"{clip.name} is HDR but this ffmpeg has no zscale/tonemap")
        if info["width"] > info["height"]:
            row["note"] = "landscape: centre 9:16 crop"
        if clip.name in args.slow:
            speed = measure_speed(clip, info)
            factor = min(SLOW_MAX, max(SLOW_MIN, speed / TARGET_VISIBLE_WIDTHS_PER_S))
            row["slow"] = round(factor * 20) / 20
            row["speed_visible_widths_per_s"] = round(speed, 3)
            if FPS * row["slow"] > info["fps"] + 0.5 and " framerate " not in filters:
                problems.append("slow-down needs ffmpeg's framerate filter")
        row["frames"] = int(round(info["duration"] * row["slow"] * FPS))
        clip_rows.append(row)
    _place_rows(media, clip_rows, args.time_zone)
    missing = set(args.slow) - {c.name for c in clips}
    if missing:
        problems.append(f"--slow names no clip: {', '.join(sorted(missing))}")
    if problems:
        print("ERROR: " + "; ".join(problems))
        return 3

    cache = out / en.ENHANCED_DIR
    photos = []
    for path in sorted(p for p in media.iterdir() if p.suffix.lower() in PHOTO_SUFFIXES):
        if stamp(path) is None:
            continue
        photos.append(ph.measure(path, en.enhance(path, cache)))
    ph.mark_duplicates(photos)
    starts = [stamp(c) for c in clips]
    gaps: dict[int, list] = {}
    for p in sorted(photos, key=lambda p: stamp(p.path)):
        k = sum(1 for s in starts if s <= stamp(p.path))
        gaps.setdefault(k, []).append(p)

    groups, segments, not_used, refused = [], [], [], []
    for k in range(len(clips) + 1):
        members = gaps.get(k, [])
        spots, last = [], None
        for p in members:
            t = stamp(p.path)
            if last is None or (t - last).total_seconds() > SPOT_GAP_S:
                spots.append([])
            spots[-1].append(p)
            last = t
        picks = []
        for spot in spots:
            fresh = [p for p in spot if not p.duplicate_of] or spot
            picks.append(max(fresh, key=lambda p: (p.score, p.id)))
        picks = sorted(sorted(picks, key=lambda p: (-p.score, p.id))[:MAX_PER_GAP],
                       key=lambda p: stamp(p.path))  # fmt: skip
        not_used += [p.id for p in members if p not in picks]
        if picks:
            keep = out / f"group-{k}"
            doc, kept, dropped = _plan_group(picks, keep / "reel-stills")
            not_used += [d.split(":")[0] for d in dropped]
            refused += dropped
            if doc is not None:
                write_plan(doc, keep / "reel-plan.json")
                frames = int(round(doc["total_seconds"] * FPS))
                groups.append({"gap": k, "dir": keep.name, "frames": frames,
                               "photos": [{"file": p.id, "score": p.score,
                                           "move": e["motion"]["move"]}
                                          for p, e in zip(kept, doc["stills"])],
                               "dropped": dropped})  # fmt: skip
        if k < len(clips) and groups and groups[-1]["gap"] == k:
            segments.append({"kind": "photos", "group": groups[-1]["dir"]})
        if k < len(clips):
            segments.append({"kind": "clip", "file": clips[k].name})
        elif groups and groups[-1]["gap"] == k:
            segments.append({"kind": "photos", "group": groups[-1]["dir"]})

    if args.fit:
        problems = _fit(clip_rows, media, sum(g["frames"] for g in groups), args.fit)
        if problems:
            print("ERROR: " + "; ".join(problems))
            return 3
    total_frames = sum(c["frames"] for c in clip_rows) + sum(g["frames"] for g in groups)
    plan = {"schema": "gms.adhoc_mixed_reel/v1", "fps": FPS, "size": list(SIZE),
            "media": str(media.resolve()), "clips": clip_rows, "groups": groups,
            "segments": segments, "not_used": sorted(set(not_used)), "refused": refused,
            "total_frames": total_frames, "total_seconds": round(total_frames / FPS, 2)}  # fmt: skip
    (out / "plan.json").write_text(json.dumps(plan, indent=2, default=str))
    print(f"plan: {out / 'plan.json'}")
    for seg in segments:
        if seg["kind"] == "clip":
            c = next(c for c in clip_rows if c["file"] == seg["file"])
            extra = f", slowed {c['slow']}x" if c["slow"] != 1.0 else ""
            if "trim_start" in c:
                extra += (
                    f", steadiest {c['trim_seconds']:.1f} s kept "
                    f"({c['trim_start']:.1f}-{c['trim_start'] + c['trim_seconds']:.1f} s)"
                )
            print(f"  clip   {c['file']}: {c['duration']:.1f} s as shot{extra} -> "
                  f"{c['frames'] / FPS:.1f} s ({c['width']}x{c['height']}, {c['fps']:.0f} fps"
                  f"{', HDR' if c['transfer'] in HDR_TRC else ''})")  # fmt: skip
            print(f"         place mid-clip: {c['place']} {c.get('gps', '')}")
        else:
            g = next(g for g in groups if g["dir"] == seg["group"])
            names = ", ".join(p["file"] for p in g["photos"])
            print(f"  photos {names} -> {g['frames'] / FPS:.1f} s")
    print(f"  not used: {', '.join(plan['not_used']) or 'none'}")
    for why in refused:
        print(f"  refused by the reel planner: {why}")
    print(f"TOTAL {plan['total_seconds']:.1f} s"
          + (f" (over the {STORY_MAX_S:.0f} s story limit)" if plan["total_seconds"] > STORY_MAX_S
             else ""))  # fmt: skip
    return 0


def _encode_clip(src: Path, row: dict, out: Path) -> None:
    w, h = SIZE
    chain = [HDR_CHAIN] if row["transfer"] in HDR_TRC else []
    chain += [f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos",
              f"crop={w}:{h}", "setsar=1"]  # fmt: skip
    if row["slow"] != 1.0:
        chain.append(f"setpts={row['slow']}*PTS")
        if FPS * row["slow"] > row["fps"] + 0.5:
            chain.append(f"framerate=fps={FPS}")
    chain += [f"fps={FPS}", "format=yuv420p"]
    cmd = ["ffmpeg", "-v", "error", "-y"]
    if "trim_start" in row:
        cmd += ["-ss", f"{row['trim_start']:.3f}", "-t", f"{row['trim_seconds'] + 0.5:.3f}"]
    cmd += ["-i", str(src)]
    if row["audio"]:
        audio = ["-map", "0:a:0", "-af",
                 (f"atempo={1 / row['slow']:.6f}," if row["slow"] != 1.0 else "")
                 + "aresample=48000,aformat=channel_layouts=stereo"]  # fmt: skip
    else:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
        audio = ["-map", "1:a:0"]
    cmd += ["-map", "0:v:0", "-vf", ",".join(chain), *audio,
            "-frames:v", str(row["frames"]), "-t", f"{row['frames'] / FPS:.6f}",
            "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-c:a", "aac", "-b:a", "192k", "-video_track_timescale", "15360",
            "-map_metadata", "-1", str(out)]  # fmt: skip
    run(cmd)


def _encode_photos(video: Path, frames: int, out: Path) -> None:
    run(["ffmpeg", "-v", "error", "-y", "-i", str(video),
         "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
         "-map", "0:v:0", "-map", "1:a:0", "-vf", f"fps={FPS},format=yuv420p",
         "-frames:v", str(frames), "-t", f"{frames / FPS:.6f}",
         "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-pix_fmt", "yuv420p",
         "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
         "-c:a", "aac", "-b:a", "192k", "-video_track_timescale", "15360",
         "-map_metadata", "-1", str(out)])  # fmt: skip


def count_frames(path: Path) -> int:
    return int(run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0",
                    "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0",
                    str(path)]).stdout.strip().split(",")[0])  # fmt: skip


def cmd_render(args) -> int:
    from gomoveshift.pipeline.photos.reel_plan import render_from_plan

    out = Path(args.out)
    plan = json.loads((out / "plan.json").read_text())
    media = Path(plan["media"])
    work = out / "segments"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    parts = []
    for i, seg in enumerate(plan["segments"]):
        target = work / f"{i:02d}.mp4"
        if seg["kind"] == "clip":
            row = next(c for c in plan["clips"] if c["file"] == seg["file"])
            _encode_clip(media / row["file"], row, target)
            want = row["frames"]
        else:
            g = next(g for g in plan["groups"] if g["dir"] == seg["group"])
            folder = out / g["dir"]
            raw = work / f"{i:02d}.photos.mp4"
            render_from_plan(folder / "reel-plan.json", folder / "reel-stills", raw)
            _encode_photos(raw, g["frames"], target)
            raw.unlink()
            want = g["frames"]
        got = count_frames(target)
        if got != want:
            print(f"ERROR: segment {i} has {got} frames, the plan says {want}")
            return 4
        parts.append(target)
        print(f"rendered segment {i}: {seg.get('file') or seg.get('group')} ({got} frames)")
    listing = work / "list.txt"
    listing.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    final = out / "mixed.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
         "-c", "copy", "-movflags", "+faststart", str(final)])  # fmt: skip
    got = count_frames(final)
    if got != plan["total_frames"]:
        print(f"ERROR: {final} has {got} frames, the plan says {plan['total_frames']}")
        return 4
    shutil.rmtree(work)
    print(f"DONE {final} ({got / FPS:.1f} s, {got} frames, matches the plan)")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="step", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--folder-id", required=True)
    f.add_argument("--dest", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--media", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--time-zone", required=True, help="the phone's zone, e.g. Europe/Dublin")
    p.add_argument(
        "--slow", nargs="*", default=[], help="clip file names the owner said move too fast"
    )
    p.add_argument(
        "--fit",
        type=float,
        default=None,
        help="trim unslowed clips to their steadiest stretch so the reel is at most this long",
    )
    r = sub.add_parser("render")
    r.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    return {"fetch": cmd_fetch, "plan": cmd_plan, "render": cmd_render}[args.step](args)


if __name__ == "__main__":
    sys.exit(main())
