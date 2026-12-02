"""The one AI step of a journal day: tidy the notes and place the photos.

One request per day. Backends:

- ``api``: a Haiku model through the Anthropic SDK (``pip install anthropic``;
  credentials from ``ANTHROPIC_API_KEY`` or an ``ant auth login`` profile; the
  model id from ``GMS_JOURNAL_MODEL``, so no id is pinned in code). Billed
  per token on the API account: a day of ~14 small photos and a page of notes is
  about 8k input and 2k output tokens.
- ``claude-cli``: the same prompt through ``claude -p --model haiku`` on the PC,
  with the photos as one labelled contact sheet; it uses the Claude plan already
  signed in there and needs no API account.
- ``none``: no model. The notes go in as written and the best photos are spread
  through them in time order. Zero tokens.

Whatever comes back is only a proposal: ``checks.py`` refuses added numbers,
missing units, bad markers and face photos before anything is written.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw

MODEL_ENV = "GMS_JOURNAL_MODEL"  # API model id for the api backend; never pinned here
PRICE_IN, PRICE_OUT = 0.10, 0.50  # USD per million tokens (prompts under 100K)
THUMB_DIM = 512
MAX_PHOTOS = 10

SYSTEM = """You tidy a traveller's own trip notes into one journal day and place his photos in it.
Rules, all of them hard:
1. Keep his words. First person, plain, his phrasing. Fix spelling, grammar, filler words and order only. No brochure words (stunning, breathtaking, nestled, hidden gem, must-see, iconic).
2. Add nothing. No history, facts, dates, numbers, names or claims that are not in NOTES. If NOTES say "the bay" and PLACES or FACTS name it, you may use that name; otherwise keep his wording.
3. Every distance, height or temperature appears in both units, metric first: "2 km (about 1.2 miles)", "470 m (about 1,540 feet)", "9°C (48°F)". Convert only numbers that are in NOTES.
4. Photos: each label (P1, P2, ...) at most once, at most 10, each listed under the paragraph whose words describe what that photo shows. Leave out photos that fit no paragraph, are soft, or repeat another.
5. Never place a photo that shows a person's face. List every label where you see a face in "faces".
6. "social_text": 1 to 3 sentences for Facebook and Instagram, taken from his words, no hashtags, no links.
7. "place_line": where the day was, as named in NOTES, e.g. "Dooneen and the Reen headland, Sheep's Head".
8. "county": the Irish county from NOTES, PLACES or FACTS ("Cork"), or "" if unknown. "area": the area or peninsula ("Sheep's Head"), or "".
Answer with the JSON object only."""

SCHEMA = {
    "type": "object",
    "properties": {
        "heading": {"type": "string"},
        "paragraphs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "photos": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["text", "photos"],
                "additionalProperties": False,
            },
        },
        "place_line": {"type": "string"},
        "social_text": {"type": "string"},
        "county": {"type": "string"},
        "area": {"type": "string"},
        "faces": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["heading", "paragraphs", "place_line", "social_text", "county", "area", "faces"],
    "additionalProperties": False,
}


@dataclass
class Draft:
    heading: str
    paragraphs: list[dict]  # {"text": str, "photos": [photo id, ...]}
    place_line: str = ""
    social_text: str = ""
    county: str = ""
    area: str = ""
    faces: list[str] = field(default_factory=list)
    # Further counties the day's photos were taken in (a recap day), from GPS.
    more_counties: list[str] = field(default_factory=list)
    backend: str = "none"
    usage: dict = field(default_factory=dict)


def labels(candidates) -> dict[str, str]:
    return {f"P{i}": p.id for i, p in enumerate(candidates, 1)}


def _thumb(photo, dim=THUMB_DIM) -> Image.Image:
    from .photos import open_upright

    im = open_upright(photo.path)
    im.thumbnail((dim, dim), Image.LANCZOS)
    return im


def _jpeg_b64(im: Image.Image) -> str:
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80)
    return base64.standard_b64encode(buf.getvalue()).decode()


def contact_sheet(candidates, cols: int = 4, tile: int = 384) -> Image.Image:
    rows = (len(candidates) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tile, rows * tile), "white")
    draw = ImageDraw.Draw(sheet)
    for i, p in enumerate(candidates):
        im = _thumb(p, tile - 8)
        x, y = (i % cols) * tile, (i // cols) * tile
        sheet.paste(im, (x + (tile - im.width) // 2, y + (tile - im.height) // 2))
        draw.rectangle([x + 4, y + 4, x + 64, y + 34], fill="black")
        draw.text((x + 10, y + 10), f"P{i + 1}", fill="white")
    return sheet


def brief(notes: str, candidates, facts: str = "", hints: dict | None = None) -> str:
    rows = []
    for label, p in zip(labels(candidates), candidates):
        bits = [label]
        if p.taken:
            bits.append(p.taken.strftime("%H:%M"))
        if p.place:
            bits.append(f"near {p.place}")
        rows.append(" | ".join(bits))
    hint_lines = [f"{k}: {v}" for k, v in (hints or {}).items() if v]
    parts = [
        "NOTES:\n" + notes.strip(),
        "PHOTOS (label | time | place from GPS):\n" + "\n".join(rows),
        "PLACES named in the notes near the photos: "
        + (", ".join(sorted({p.place for p in candidates if p.place})) or "none found"),
    ]
    if facts.strip():
        parts.append(
            "FACTS (settled spellings and facts; reference only, add nothing from here):\n"
            + facts.strip()
        )
    if hint_lines:
        parts.append("GIVEN:\n" + "\n".join(hint_lines))
    return "\n\n".join(parts)


def _draft_from(data: dict, candidates, backend: str, usage: dict) -> Draft:
    ids = labels(candidates)
    paragraphs = []
    for para in data.get("paragraphs") or []:
        text = str(para.get("text", "")).strip()
        photos = [ids.get(str(x).strip().upper(), f"?{x}") for x in para.get("photos") or []]
        if text or photos:
            paragraphs.append({"text": text, "photos": photos})
    return Draft(
        heading=str(data.get("heading", "")).strip(),
        paragraphs=paragraphs,
        place_line=str(data.get("place_line", "")).strip(),
        social_text=str(data.get("social_text", "")).strip(),
        county=str(data.get("county", "")).strip(),
        area=str(data.get("area", "")).strip(),
        faces=[ids.get(str(x).strip().upper(), f"?{x}") for x in data.get("faces") or []],
        backend=backend,
        usage=usage,
    )


def via_api(notes, candidates, facts="", hints=None, client=None, model=None) -> Draft:
    model = model or os.environ.get(MODEL_ENV, "").strip()
    if not model:
        raise RuntimeError(
            f"the api backend needs {MODEL_ENV} set to a Haiku model id; "
            "or use --ai claude-cli, which needs no API account"
        )
    if client is None:
        try:
            import anthropic
        except ImportError as exc:
            raise RuntimeError(
                "the api backend needs the anthropic package: pip install anthropic"
            ) from exc
        client = anthropic.Anthropic()
    content: list[dict] = [{"type": "text", "text": brief(notes, candidates, facts, hints)}]
    for label, p in zip(labels(candidates), candidates):
        content.append({"type": "text", "text": label})
        content.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/jpeg",
                    "data": _jpeg_b64(_thumb(p)),
                },
            }
        )
    response = client.messages.create(
        model=model,
        max_tokens=8000,
        system=SYSTEM,
        messages=[{"role": "user", "content": content}],
        output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("the model declined this day; run again with --ai none")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("the model ran out of room before finishing; nothing was written")
    text = next(b.text for b in response.content if b.type == "text")
    usage = {
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
    }
    usage["usd"] = round(
        usage["input_tokens"] * PRICE_IN / 1e6 + usage["output_tokens"] * PRICE_OUT / 1e6, 5
    )
    return _draft_from(json.loads(text), candidates, "api", usage)


def via_cli(notes, candidates, facts="", hints=None, run=subprocess.run, claude="claude") -> Draft:
    if not shutil.which(claude) and run is subprocess.run:
        raise RuntimeError("claude-cli backend: the claude command is not on PATH")
    with tempfile.TemporaryDirectory(prefix="journal-day-") as tmp:
        sheet = Path(tmp) / "photos.jpg"
        contact_sheet(candidates).save(sheet, "JPEG", quality=85)
        prompt = (
            SYSTEM
            + f"\n\nThe photos are one contact sheet at {sheet}; each tile is labelled P1, P2, ... top-left. "
            "Read it, then answer.\n\nThe JSON object has exactly these keys: "
            + json.dumps(SCHEMA["properties"])
            + "\n\n"
            + brief(notes, candidates, facts, hints)
        )
        proc = run(
            [
                claude,
                "-p",
                prompt,
                "--model",
                "haiku",
                "--output-format",
                "json",
                "--allowedTools",
                "Read",
                "--max-turns",
                "4",
            ],
            capture_output=True,
            text=True,
            timeout=600,
            cwd=tmp,
        )
    if proc.returncode != 0:
        raise RuntimeError(f"claude -p failed ({proc.returncode}): {proc.stderr.strip()[:300]}")
    envelope = json.loads(proc.stdout)
    text = str(envelope.get("result", "")).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise RuntimeError("claude -p gave no JSON object")
    usage = {"usd": envelope.get("total_cost_usd"), **(envelope.get("usage") or {})}
    return _draft_from(json.loads(text[start : end + 1]), candidates, "claude-cli", usage)


_MARKER = re.compile(r"^\[photo\s+(\d+)\]$", re.IGNORECASE)


def _placed_by_markers(paras, in_time):
    """Honour ``[photo N]`` lines in the notes: photo N is the Nth candidate in
    time order, placed in the paragraph whose words follow it. Returns the
    paragraphs and whether any marker named a photo; numbers past the last
    candidate, repeats and anything beyond MAX_PHOTOS are dropped."""
    out, used = [], []
    for para in paras:
        ids, words = [], []
        for line in para.split("\n"):
            m = _MARKER.match(line.strip())
            if not m:
                words.append(line)
                continue
            n = int(m.group(1))
            if 1 <= n <= len(in_time) and in_time[n - 1].id not in used and len(used) < MAX_PHOTOS:
                used.append(in_time[n - 1].id)
                ids.append(in_time[n - 1].id)
        out.append({"text": "\n".join(words).strip(), "photos": ids})
    out = [o for o in out if o["text"] or o["photos"]] or [{"text": "", "photos": []}]
    return out, bool(used)


def without_ai(notes, candidates, hints=None) -> Draft:
    """Zero tokens: the notes as written. Photos go where the notes' ``[photo N]``
    lines put them; with no such lines, the best photos are spread in time order."""
    from .checks import add_units

    hints = hints or {}
    lines = add_units(notes.strip()).replace("\r\n", "\n").split("\n")
    heading = ""
    if lines and lines[0].startswith("#"):
        heading = lines.pop(0).lstrip("#").strip()
    paras = [p.strip() for p in "\n".join(lines).split("\n\n") if p.strip()]
    in_time = sorted(candidates, key=lambda p: (p.taken is None, p.taken, p.id))
    out, marked = _placed_by_markers(paras, in_time)
    if not marked:
        best = {p.id for p in sorted(candidates, key=lambda p: -p.score)[:MAX_PHOTOS]}
        picks = [p for p in in_time if p.id in best]
        texts = [o["text"] for o in out if o["text"]]
        out = [{"text": t, "photos": []} for t in texts] or [{"text": "", "photos": []}]
        for i, p in enumerate(picks):
            out[min(len(out) - 1, i * len(out) // max(1, len(picks)))]["photos"].append(p.id)
    paras = [o["text"] for o in out if o["text"]]
    first = ""
    for sentence in re.split(r"(?<=[.!?])\s+", paras[0] if paras else ""):
        if first and len(first) + len(sentence) > 280:
            break
        first = f"{first} {sentence}".strip()
    return Draft(
        heading=heading or hints.get("heading", ""),
        paragraphs=out,
        place_line=hints.get("place", ""),
        social_text=first,
        county=hints.get("county", ""),
        area=hints.get("area", ""),
        backend="none",
    )
