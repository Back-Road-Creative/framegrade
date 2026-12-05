"""The CPU route's child (``day_reels.render_on_cpu``): one day reel's privacy render
with no GPU visible, so a backlog render keeps the card (owner rule R19).

``python -m gomoveshift.publishing.day_reel_cpu '<job json>'`` renders ``source`` to
``output`` and writes ``{"evidence": ...}`` (exit 0) or ``{"error": ...}`` (exit 3, a
render that ran and failed) to the job's ``result`` path."""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main(argv) -> int:
    from gomoveshift.publishing import day_reels

    job = json.loads(argv[1])
    result = Path(job["result"])
    try:
        evidence = day_reels._default_renderer(
            Path(job["source"]), Path(job["output"]), Path(job["mask"]), **job["shown"]
        )
    except Exception as exc:  # noqa: BLE001 -- reported to the parent, which refuses the reel
        answer = {"error": f"{type(exc).__name__}: {exc}"}
        if isinstance(exc, day_reels.SubjectCoveredError):  # where the text went, and why
            answer["text_layout"] = exc.layout
        result.write_text(json.dumps(answer, default=str), encoding="utf-8")
        return day_reels.CPU_RENDER_FAILED
    result.write_text(json.dumps({"evidence": evidence}, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
