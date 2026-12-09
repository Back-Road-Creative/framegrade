"""Where a clip's subject is and where each line of its text would go, for one real clip.

``python -m gomoveshift.publishing.day_reel_text_check CLIP [--title T] [--country CC]
[--place P] [--quote Q [--quote-source QUOTE.json]] [--png OUT.png]`` reads CLIP the way a day reel's burn does
(``day_reels.plan_burn``: every person and animal the COCO detector finds, then each line
placed clear of them) and prints, as JSON, every detection's box, the subject box over each
line's seconds, the box each line was given and whether the burn's gate would pass. It
encodes nothing and queues nothing. With ``--png`` it also draws one frame (from the
middle of the clip) with every detection's box in yellow, each line's subject box in red
and each line's text box in green, so a person can see the right thing was boxed.
Exit 0 when the gate passes, 1 when text would touch the subject, 2 when it can't run.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def _draw(source: Path, plan, out: Path) -> None:
    """One frame from the middle of ``source`` with the boxes drawn on it, to ``out``."""
    from PIL import Image, ImageDraw

    last = plan.samples[-1].t if plan.samples else 0.0
    width, height = plan.frame
    with tempfile.TemporaryDirectory(prefix="text-check-") as tmp:
        still = Path(tmp) / "frame.png"
        cmd = ["ffmpeg", "-nostats", "-loglevel", "error", "-ss", f"{last / 2:g}"]
        cmd += ["-i", str(source), "-frames:v", "1", "-vf", f"scale={width}:{height}"]
        subprocess.run(cmd + ["-y", str(still)], check=True, capture_output=True)  # noqa: S603
        with Image.open(still) as image:
            image = image.convert("RGB")
    pen = ImageDraw.Draw(image)
    stroke = max(2, width // 270)
    for sample in plan.samples:
        if sample.box:
            pen.rectangle(sample.box, outline=(255, 220, 0), width=1)
    for box in plan.record["subject"].values():
        if box:
            pen.rectangle(box, outline=(255, 0, 0), width=stroke)
    for item in plan.boxes:
        pen.rectangle([round(v) for v in item.box], outline=(0, 255, 0), width=stroke)
    image.save(out)


def main(argv=None) -> int:
    from . import day_reels, reel_quote

    parser = argparse.ArgumentParser(prog="day_reel_text_check", description=__doc__.split("\n")[0])
    parser.add_argument("clip", type=Path)
    parser.add_argument("--title", default="", help="title card words (e.g. 'Sat 5 Dec 2026')")
    parser.add_argument("--country", default=None, help="flag over the title (e.g. IE)")
    parser.add_argument("--place", default="", help="place line (e.g. 'County Donegal')")
    parser.add_argument("--quote", default="", help="quote faded in after the title")
    parser.add_argument(
        "--quote-source",
        type=Path,
        default=None,
        help="the quote's record (reel_quote pick): its attribution is burned after the words",
    )
    parser.add_argument("--png", type=Path, default=None, help="draw the boxes on a frame here")
    args = parser.parse_args(argv)
    if not args.clip.is_file():
        print(f"no clip at {args.clip}", file=sys.stderr)
        return 2
    report: dict = {}
    with tempfile.TemporaryDirectory(prefix="text-check-flag-") as flags:
        try:
            flag = day_reels.draw_flag(args.country, Path(flags)) if args.title else None
            source = reel_quote.load_record(args.quote_source) if args.quote_source else None
            quote = reel_quote.shown_text(args.quote, source)
            plan = day_reels.plan_burn(args.clip, args.title, args.place, flag, quote, report)
        except (RuntimeError, ValueError) as exc:
            print(f"refused before layout: {exc}", file=sys.stderr)
            return 2
    try:
        day_reels._check_subject_clear(plan.boxes, plan.samples, plan.record)
        verdict = 0
    except day_reels.SubjectCoveredError:
        verdict = 1
    out = {
        "clip": str(args.clip),
        "frame": list(plan.frame),
        "place_shown": plan.place,
        "place_note": report.get("place_note", ""),
        "safe_zone": list(day_reels.safe_zone(*plan.frame)),
        "samples": [{"t": s.t, "subject": list(s.box) if s.box else None} for s in plan.samples],
        "text_layout": plan.record,
        "lines": [{"text": item.label, "box": [round(v) for v in item.box]} for item in plan.boxes],
        "gate": "pass" if verdict == 0 else "refused: text touches the subject",
    }
    if args.png:
        _draw(args.clip, plan, args.png)
        out["png"] = str(args.png)
    print(json.dumps(out, indent=2))
    return verdict


if __name__ == "__main__":
    sys.exit(main())
