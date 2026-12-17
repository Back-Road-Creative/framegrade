"""The day's reel in ``preview.html`` is the FINISHED reel, the one that will post.

The owner approved a reel from a preview that showed the raw mix (2026-12-07): the
stabilise, grade, title card, flag, place line, site text and quote are burned only
when ``day-reels`` renders it. So the preview step renders the finished reel itself
(``day_reels.render_standalone_clip``: the same prepare step and the same burn the
queue runs), links that file, and records what it was rendered from in
``reel-preview.json``. The hand-over to ``day-reels`` is refused unless that record
says ``finished`` and matches the video and words being handed over; the request then
carries the inputs' digest, and the queue step refuses a reel whose inputs differ.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Callable, Optional

from ..publishing import day_reels

RECORD = "reel-preview.json"
DIR = "reel-preview"
SCHEMA = "gms.day_reel_preview/v1"
MARKER = "<!--reel-preview-->"
_BANNER_OK = "Ready to look over)"
_BANNER_NO = "Not approvable: the reel is not the finished version)"


def render(
    out: Path,
    video: Path,
    request: "day_reels.DayReelRequest",
    link: str,
    *,
    renderer: Optional[Callable] = None,
) -> dict:
    """Render the finished reel into ``<out>/reel-preview/`` and write the record.
    A render that cannot be made is recorded ``not-finished`` with the reason, never
    skipped: the preview then says the reel is not approvable."""
    out, video = Path(out), Path(video)
    inputs = day_reels.reel_render_inputs(
        request, link, day_reels._file_sha256(video), request.country
    )
    record = {
        "schema": SCHEMA,
        "inputs": inputs,
        "inputs_sha256": day_reels.reel_render_inputs_sha256(inputs),
    }
    render_one = renderer or day_reels.render_standalone_clip
    try:
        receipt = render_one(
            video,
            out / DIR,
            place=request.place,
            title=inputs["title"],
            country=request.country,
            quote=inputs["quote"],
            quote_source=request.quote_source or "",
            quote_at=inputs["quote_at"],
        )
        finished = out / DIR / day_reels.RENDER_NAME
        if not finished.is_file():
            raise day_reels.StandaloneRenderError("the render left no file")
        record.update(
            status="finished",
            file=f"{DIR}/{day_reels.RENDER_NAME}",
            output_sha256=day_reels._file_sha256(finished),
            place_shown=receipt.get("place_shown", ""),
            notes=list(receipt.get("notes") or []),
        )
    except (day_reels.StandaloneRenderError, OSError) as exc:
        record.update(status="not-finished", reason=str(exc))
    (out / RECORD).write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    return record


def section_html(record: Optional[dict], *, why: str = "") -> str:
    """The reel's block for ``preview.html``. ``record`` None means there is a reel
    but it was not rendered (``why``): said as not approvable, never as the reel."""
    if record and record.get("status") == "finished":
        i = record["inputs"]
        lines = [f"Title card: {i['title']}"]
        if i["country"]:
            lines.append(f"Flag: {i['country']}")
        if record.get("place_shown") or i["place"]:
            lines.append(f"Place line: {record.get('place_shown') or i['place']}")
        if i["quote"]:
            lines.append(f"Quote: {i['quote']}")
        lines.append("Site text: gomoveshift.com")
        facts = "".join(f"<li>{html.escape(x)}</li>" for x in lines)
        return (
            "<h2>Reel (the finished version that will post)</h2>"
            f"<div class=card><video controls playsinline preload=metadata width=100% "
            f"src='{html.escape(record['file'])}'></video><ul>{facts}</ul>"
            "<p>Rendered with the same steps the queue runs. The video is a separate file "
            "beside this page: send both.</p></div>"
        )
    reason = html.escape(why or (record or {}).get("reason", "not rendered"))
    return (
        "<h2>Reel</h2><div class=card><p class=err>NOT THE FINISHED VERSION: NOT "
        f"APPROVABLE.</p><p>{reason}</p></div>"
    )


def apply(out: Path, record: Optional[dict], *, why: str = "") -> None:
    """Put the reel's block into the page ``write_preview`` wrote, and when the reel
    is not the finished version say so in the banner as well."""
    page = Path(out) / "preview.html"
    if not page.is_file():
        return
    text = page.read_text(encoding="utf-8").replace(MARKER, section_html(record, why=why), 1)
    if not record or record.get("status") != "finished":
        text = text.replace(_BANNER_OK, _BANNER_NO, 1)
    page.write_text(text, encoding="utf-8")


def require_finished(out: Path, inputs_sha256: str) -> str:
    """The code gate before a local reel video is handed to ``day-reels``: the preview
    rendered it finished, from these very inputs, and the file is still the one shown.
    Returns the digest to carry in the request; ``ValueError`` says what is wrong."""
    path = Path(out) / RECORD
    if not path.is_file():
        raise ValueError(f"no {RECORD}: the preview has not shown the finished reel")
    record = json.loads(path.read_text(encoding="utf-8"))
    if record.get("status") != "finished":
        raise ValueError(
            f"the preview's reel is not the finished version ({record.get('reason', '')})"
        )
    if record.get("inputs_sha256") != inputs_sha256:
        raise ValueError("the reel's video, title, place, flag or quote changed after the preview")
    finished = Path(out) / record["file"]
    if not finished.is_file() or day_reels._file_sha256(finished) != record["output_sha256"]:
        raise ValueError("the previewed reel file is missing or changed")
    return inputs_sha256
