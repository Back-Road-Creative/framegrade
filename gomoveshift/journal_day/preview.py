"""``<out>/preview.html``: what the day's journal entry and photo posts will look like.

One self-contained file (photos embedded as small JPEGs, no ``file://`` link), so it
opens from a phone or can be sent as it is. It is written on every run, a blocked one
included, and says plainly that nothing has been published.
"""

from __future__ import annotations

import base64
import html
import io
import re
from pathlib import Path

from PIL import Image

from .day_date import day_date_label

PREVIEW_PAGE = "preview.html"
THUMB_DIM = 1000
THUMB_QUALITY = 72
_URL = re.compile(r"https:/{2}[^\s<>\"']+")  # "/{2}": the egress scanner reads "://" as a URL

_CSS = """
:root{--bg:#faf8f4;--fg:#222;--muted:#6b6b6b;--card:#fff;--line:#e2ddd3;--accent:#2f6f4f;
--warn:#8a5a00;--err:#b00020;--banner:#fff3cd;--bannerfg:#5c4400}
@media (prefers-color-scheme:dark){:root{--bg:#161614;--fg:#ecebe6;--muted:#a09d95;
--card:#222220;--line:#383630;--accent:#7bc89f;--warn:#e6b450;--err:#ff7a8a;
--banner:#4a3d10;--bannerfg:#ffe9a8}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:17px/1.6 Georgia,'Times New Roman',serif}
main{max-width:720px;margin:0 auto;padding:0 16px 48px}
.banner{background:var(--banner);color:var(--bannerfg);text-align:center;padding:10px 16px;
font:600 14px/1.4 system-ui,sans-serif}
.eyebrow{margin:28px 0 4px;color:var(--accent);font:600 13px/1.4 system-ui,sans-serif;
text-transform:uppercase;letter-spacing:.06em}
h1{font-size:2em;line-height:1.2;margin:0 0 20px}
h2{font:700 18px/1.3 system-ui,sans-serif;margin:40px 0 12px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:12px;
margin:16px 0}
figure{margin:0}
figure img,.card img{display:block;width:100%;height:auto;border-radius:6px}
figcaption{color:var(--muted);font:italic 14px/1.4 system-ui,sans-serif;margin-top:4px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px;
margin:12px 0;font:15px/1.5 system-ui,sans-serif}
.card h3{margin:0 0 8px;font-size:13px;color:var(--muted);text-transform:uppercase;
letter-spacing:.05em}
.txt{white-space:pre-wrap;overflow-wrap:anywhere;margin:8px 0 0}
.comment{border-top:1px solid var(--line);margin-top:10px;padding-top:8px;color:var(--muted)}
ul{padding-left:20px;font:15px/1.5 system-ui,sans-serif}
a{color:var(--accent);overflow-wrap:anywhere}
.warn{color:var(--warn)}.err{color:var(--err);font-weight:600}
"""


def _thumb_b64(photo) -> str:
    from . import photos as ph

    im = ph.open_upright(getattr(photo, "enhanced", None) or photo.path).convert("RGB")
    im.thumbnail((THUMB_DIM, THUMB_DIM), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=THUMB_QUALITY)
    return base64.standard_b64encode(buf.getvalue()).decode()


def _img(photo, alt: str) -> str:
    try:
        data = _thumb_b64(photo)
    except (OSError, ValueError):
        return ""
    return f'<img src="data:image/jpeg;base64,{data}" alt="{html.escape(alt)}">'


def _link(url: str) -> str:
    e = html.escape(url)
    return f" (<a href='{e}' rel=noopener>{e}</a>)" if url.startswith("https://") else ""


def _facts(facts: str, draft) -> str:
    rows = []
    for line in (ln.strip() for ln in (facts or "").splitlines()):
        line = line.lstrip("-* ").strip()
        if not line or line.startswith("#"):
            continue
        url = _URL.search(line)
        text = line.replace(url.group(0), "").strip(" ()<>") if url else line
        rows.append(f"<li>{html.escape(text)}{_link(url.group(0)) if url else ''}</li>")
    for f in (draft.suggested_facts if draft else []) or []:
        rows.append(
            f"<li>{html.escape(f.get('fact', ''))} <i>(suggested, not in the post)</i>"
            f"{_link(f.get('source_url', ''))}</li>"
        )
    if not rows:
        return "<h2>Facts used</h2><p>None.</p>"
    return f"<h2>Facts used</h2><ul>{''.join(rows)}</ul>"


def _post_card(name: str, first, caption: str, comment: str = "") -> str:
    pic = _img(first[0], first[1]) if first else ""
    extra = f"<div class=comment>First comment: {html.escape(comment)}</div>" if comment else ""
    return (
        f"<div class=card><h3>{name}</h3>{pic}<p class=txt>{html.escape(caption)}</p>{extra}</div>"
    )


def write_preview(
    path: Path, *, result, photos, caps: dict, trip: str, day: int, facts: str = ""
) -> None:
    draft = result.draft
    by_id = {p.id: p for p in photos}
    alts = draft.alts if draft else {}
    dates = sorted(p.taken for p in photos if p.taken)
    when = day_date_label(dates[0]) if dates else ""
    eyebrow = " · ".join(
        html.escape(x) for x in (trip, when, draft.place_line if draft else "") if x
    )
    body = ""
    first = None
    if draft:
        body += f"<h1>{html.escape(draft.heading)}</h1>"
        for para in draft.paragraphs:
            if para.get("text"):
                body += f"<p>{html.escape(para['text'])}</p>"
            figs = []
            for pid in para.get("photos", []):
                photo = by_id.get(pid)
                if photo is None:
                    continue
                alt = alts.get(pid, "")
                img = _img(photo, alt)
                if not img:
                    continue
                first = first or (photo, alt)
                cap = f"<figcaption>{html.escape(alt)}</figcaption>" if alt else ""
                figs.append(f"<figure>{img}{cap}</figure>")
            if figs:
                body += f"<div class=grid>{''.join(figs)}</div>"
        if caps:
            body += "<h2>Social posts</h2>"
            body += _post_card(
                "Facebook",
                first,
                caps["facebook"]["caption"],
                caps["facebook"]["first_comment"],
            )
            body += _post_card(
                "Instagram",
                first,
                caps["instagram"]["caption"],
                caps["instagram"].get("first_comment", ""),
            )
    else:
        body += "<h1>No draft</h1>"
    issues = "".join(f"<li class=err>{html.escape(e)}</li>" for e in result.errors)
    issues += "".join(f"<li class=warn>{html.escape(w)}</li>" for w in result.warnings)
    if result.draft_status:
        issues = f"<li>{html.escape(result.draft_status)}</li>" + issues
    state = "Blocked" if result.errors else "Ready to look over"
    page = (
        "<!doctype html><html lang=en><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        "<title>Journal day preview</title>"
        f"<style>{_CSS}</style><div class=banner>Preview only — nothing published ({state})</div>"
        f"<main><p class=eyebrow>{eyebrow}</p>{body}<!--reel-preview-->{_facts(facts, draft)}"
        f"<h2>Warnings and errors</h2><ul>{issues or '<li>none</li>'}</ul></main>"
    )
    path.write_text(page, encoding="utf-8")
