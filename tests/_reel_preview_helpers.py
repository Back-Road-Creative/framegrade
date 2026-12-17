"""Shared by the journal-day tests that hand a reel video to day-reels: the preview step
must have rendered the finished reel first (a fake renderer, no encode)."""

from __future__ import annotations

from pathlib import Path

from gomoveshift.journal_day import build
from gomoveshift.journal_day import reel_preview as rp
from gomoveshift.publishing import day_reels


def fake_finished_render(calls=None):
    def render(source, out_dir, **kw):
        if calls is not None:
            calls.append({"source": source, **kw})
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / day_reels.RENDER_NAME).write_bytes(b"finished reel")
        return {"place_shown": kw.get("place", ""), "notes": []}

    return render


def preview_reel(args, out, renderer=None):
    """Run the preview step's render for ``args.reel_video`` as the handler does."""
    from gomoveshift.cli.handlers import journal_day as jd

    common = jd._reel_common(build, args, out)
    return rp.render(
        out,
        Path(args.reel_video),
        jd._local_reel_request(common),
        common["journal_url"],
        renderer=renderer or fake_finished_render(),
    )
