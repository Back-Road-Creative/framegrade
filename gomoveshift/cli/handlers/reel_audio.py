"""``gomoveshift reel-audio <video>...``: score each clip's sound for a reel pick.

The owner's rule picks a reel's clips by content, sound, sharpness, brightness
and colours; this is the sound part, measured the same way the day-reel render
checks a finished reel (``pipeline.reel_audio``). Best sound first. Reads only.
"""

from __future__ import annotations

import json
from pathlib import Path

from ...pipeline.reel_audio import describe, measure_audio, problems, sound_score

__all__ = ["cmd_reel_audio"]


def _row(path: Path) -> dict:
    try:
        report = measure_audio(path)
    except (RuntimeError, OSError, ValueError) as exc:
        return {"file": str(path), "score": None, "problems": [], "error": str(exc)[:300]}
    found = problems(report)
    return {
        "file": str(path),
        "score": sound_score(report),
        "problems": list(found),
        "sound": describe(found),
        "integrated_lufs": report.integrated_lufs,
    }


def cmd_reel_audio(args, config=None) -> int:
    rows = [_row(Path(p)) for p in args.videos]
    rows.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0), r["file"]))
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        for row in rows:
            if row["score"] is None:
                print(f"  -  {row['file']}: not measured ({row['error']})")
                continue
            lufs = row["integrated_lufs"]
            loud = f"{lufs:.1f} LUFS" if isinstance(lufs, float) else "no level"
            print(f"{row['score']:3d}  {row['file']}  {loud}  {row['sound']}")
    return 1 if any(r["score"] is None for r in rows) else 0
