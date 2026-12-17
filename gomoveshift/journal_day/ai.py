"""The one AI step of a journal day: tidy the notes and place the photos.

One request per day. Backends:

- ``api``: a Haiku model through the Anthropic SDK (``pip install anthropic``;
  credentials from ``ANTHROPIC_API_KEY`` or an ``ant auth login`` profile; the
  model id from ``GMS_JOURNAL_MODEL``, so no id is pinned in code). Billed
  per token on the API account: a day of ~14 small photos and a page of notes is
  about 8k input and 2k output tokens.
- ``claude-cli``: the same prompt through ``claude -p --model sonnet`` on the PC,
  with the photos as one labelled contact sheet; it uses the Claude plan already
  signed in there and needs no API account.
- ``none``: no model. The notes go in as written and the best photos are spread
  through them in time order. Zero tokens.

A draft that still reads as dictation (``checks.transcribed``) is sent back once
with the sentences named; if it comes back the same it is kept, with a warning.

Whatever comes back is only a proposal. Its shape is checked against
``SCHEMA`` (both backends; one retry with the problem named, then the day
fails closed), and ``checks.py`` refuses added numbers, names, missing units,
bad markers and face photos before anything is written. The model's
``suggested_facts`` are never put in the text: they are listed on the review
page for the owner to add to the journey's facts file if he wants them.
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
from urllib.parse import urlsplit

from PIL import Image, ImageDraw

from .. import llm_cli, spend
from . import checks

DRAFT_MODEL = "sonnet"  # claude-cli draft model (an alias; Haiku came back as dictation)
MODEL_ENV = "GMS_JOURNAL_MODEL"  # API model id for the api backend; never pinned here
# USD per million tokens (input, output) by model id, for run.json's cost. The
# model is whatever GMS_JOURNAL_MODEL names, so the price follows it; an id not
# listed records usd as None rather than a wrong figure.
# Keyed by (family, version) so no model id is spelled out here; a dated id
# such as Haiku 4.5's snapshot prices as its model.
PRICES = {
    ("haiku", "4.5"): (1.00, 5.00),  # Claude Haiku 4.5
    ("haiku", "5.5"): (0.10, 0.50),  # Claude Haiku 5.5 (prompts up to 100K tokens)
}
_MODEL_ID = re.compile(r"^claude-([a-z]+)-(\d+)-(\d+)(?:-\d{8})?$")
THUMB_DIM = 512
MAX_PHOTOS = 10
MAX_ALT = 125
MAX_SUGGESTED_FACTS = 3

SYSTEM = """You tidy a traveller's own trip notes into one journal day and place his photos in it.
Rules, all of them hard:
1. NOTES are free-flow dictation, not a script: interpret them, don't transcribe them. Write a polished first-person journal entry in his voice, confident and well-travelled, in the past tense and the register of a written desk piece. Never narrate as dictation (\"I'm here now\", \"now I'm headed to\", \"I got a picture of it\"); say what happened, as a writer looking back would. Keep every place, event and detail he gives and what he meant by it; rebuild sentences, merge and reorder freely so the day flows. Drop what he said to the assistant rather than to readers (what to do with photos or reels, "you'll have to look that up", "so those are my notes"), hedges ("I'm not sure", "I forget"), repeats and filler. No brochure words (stunning, breathtaking, nestled, hidden gem, must-see, iconic).
2. Add nothing he did not write: no history, facts, dates, numbers, names or claims that are not in NOTES. You may use a fact or spelling from FACTS where it fits what NOTES say. If NOTES say "the bay" and PLACES or FACTS name it, you may use that name; otherwise keep his wording. When NOTES ask a question or say he must find out what something is or why ("we'll have to figure out what that is"), answer it in the entry in a sentence or two from FACTS, stated only as FACTS state it; if FACTS do not answer it, leave the question out, and never write that it is unknown or that nobody could say.
3. Every distance, height or temperature appears in both units, metric first: "2 km (about 1.2 miles)", "470 m (about 1,540 feet)", "9°C (48°F)". Convert only numbers that are in NOTES or FACTS.
4. Photos: every photo under PICTURES HE SAYS HE TOOK is placed, under the paragraph about what it shows. Each label (P1, P2, ...) at most once, at most 10, each listed under the paragraph whose words describe what that photo shows. Leave out photos that fit no paragraph, are soft, or repeat another.
5. Never place a photo that shows a face close enough to recognise; a small, distant figure (a farmer down the road) is not a face. List every label where you see a recognisable face in "faces".
6. "social_text": 1 to 3 sentences for Facebook and Instagram, taken from his words, no hashtags, no links. It summarises the whole day's main moments in order; skip none of them.
7. "place_line": where the day was, using only place names NOTES name, e.g. "Dooneen and the Reen headland, Sheep's Head".
8. "country": the country from NOTES, PLACES or FACTS, or "". "region": the region (county, state or province) from NOTES, PLACES or FACTS, e.g. "Cork" or "North Carolina", or "". "area": the area, park or peninsula NOTES name, or "".
9. "photo_alts": for each photo you placed, {"photo": label, "alt": a plain label of at most 6 words}: the place it was taken when NOTES or FACTS name it (e.g. "Granny's Pass"), else one plain subject (e.g. "Sheep on the road"). Never list or detail what can be seen in the photo, no commas, no people's names, no brochure words, and no place name unless NOTES or FACTS name it.
10. "feature": the one thing the day's photos or reel show that NOTES name in his words (a waterfall, a trail or path he walked, a beach, a cliff, a landmark, farm animals), e.g. "the waterfall above the glen" or "cows on a hill farm", at most 60 characters; "" when NOTES name none. Never a place alone, never a word NOTES don't use.
11. "suggested_facts": at most 3 short facts you think would add to this day, each with "source_url", a public web page that states it. They are only suggestions for him to check: never put them in the text, the place line or the social text.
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
        "country": {"type": "string"},
        "region": {"type": "string"},
        "area": {"type": "string"},
        "feature": {"type": "string"},
        "faces": {"type": "array", "items": {"type": "string"}},
        "photo_alts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"photo": {"type": "string"}, "alt": {"type": "string"}},
                "required": ["photo", "alt"],
                "additionalProperties": False,
            },
        },
        "suggested_facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"fact": {"type": "string"}, "source_url": {"type": "string"}},
                "required": ["fact", "source_url"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "heading",
        "paragraphs",
        "place_line",
        "social_text",
        "country",
        "region",
        "area",
        "faces",
        "photo_alts",
        "suggested_facts",
    ],
    "additionalProperties": False,
}


SENTENCES_SCHEMA = {  # the sentence rewrite's answer, not the draft's
    "type": "object",
    "properties": {
        "sentences": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"old": {"type": "string"}, "new": {"type": "string"}},
                "required": ["old", "new"],
            },
        }
    },
    "required": ["sentences"],
}


def schema_problems(data, schema: dict = SCHEMA, at: str = "reply") -> list[str]:
    """Where ``data`` breaks ``schema`` (the subset SCHEMA uses: types,
    properties, required, additionalProperties false, items), plus the limits
    structured outputs cannot carry (alt length, suggested-fact count, https
    sources). [] when it fits."""
    kind = schema.get("type")
    py = {"object": dict, "array": list, "string": str}.get(kind)
    if py and not isinstance(data, py):
        return [f"{at} must be a {kind}"]
    out: list[str] = []
    if kind == "object":
        props = schema.get("properties", {})
        out += [f"{at} is missing {k!r}" for k in schema.get("required", []) if k not in data]
        if schema.get("additionalProperties") is False:
            out += [f"{at} has an unknown key {k!r}" for k in data if k not in props]
        for k, sub in props.items():
            if k in data:
                out += schema_problems(data[k], sub, f"{at}.{k}")
    elif kind == "array":
        for i, item in enumerate(data):
            out += schema_problems(item, schema.get("items", {}), f"{at}[{i}]")
    if at == "reply" and not out:
        facts = data["suggested_facts"]
        if len(facts) > MAX_SUGGESTED_FACTS:
            out.append(f"suggested_facts has {len(facts)} items; at most {MAX_SUGGESTED_FACTS}")
        out += [
            f"suggested_facts[{i}].source_url must be an https:// page"
            for i, f in enumerate(facts)
            # A grounding redirect is dropped in _draft_from, not retried.
            if not (_is_https_page(f["source_url"]) or is_search_redirect(f["source_url"]))
        ]
        out += [
            f"photo_alts[{i}].alt is {len(a['alt'])} characters; at most {MAX_ALT}"
            for i, a in enumerate(data["photo_alts"])
            if len(a["alt"].strip()) > MAX_ALT
        ]
    return out


SEARCH_REDIRECTS = frozenset({"vertexaisearch.cloud.google.com"})


def is_search_redirect(url: str) -> bool:
    """A search engine's redirect link (Antigravity's grounding), not a real page."""
    try:
        return (urlsplit(url.strip()).hostname or "").lower() in SEARCH_REDIRECTS
    except ValueError:
        return False


def _is_https_page(url: str) -> bool:
    """True for an https:// address with a dotted host and no spaces, that is not a
    search-redirect link.

    Parsed with urlsplit rather than a URL-shaped regex literal, which the
    outbound-hosts scanner would read as an address."""
    url = url.strip()
    if not url or any(c.isspace() for c in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = parts.hostname or ""
    return parts.scheme == "https" and "." in host.strip(".") and not is_search_redirect(url)


@dataclass
class Draft:
    heading: str
    paragraphs: list[dict]  # {"text": str, "photos": [photo id, ...]}
    place_line: str = ""
    social_text: str = ""
    country: str = ""
    region: str = ""  # bare: "Cork", "North Carolina" (regions.label adds "County ")
    area: str = ""
    # What the day's photos or reel show, in the notes' words ("" when they name none):
    # it leads the place line when that is only a place (``build._lead_with_feature``).
    feature: str = ""
    faces: list[str] = field(default_factory=list)
    # Further regions the day's photos were taken in (a recap day), from GPS.
    more_regions: list[str] = field(default_factory=list)
    # Photo id -> short literal description (the site's img alt); empty with --ai none.
    alts: dict[str, str] = field(default_factory=dict)
    # {"fact", "source_url"}: shown on the review page only, never in the text.
    suggested_facts: list[dict] = field(default_factory=list)
    backend: str = "none"
    usage: dict = field(default_factory=dict)
    # How the photos were placed in the paragraphs (``build`` records it per pick).
    pick_note: str = ""
    # Problems the draft kept after its retry (it still reads as dictation).
    warnings: list[str] = field(default_factory=list)


def labels(candidates) -> dict[str, str]:
    return {f"P{i}": p.id for i, p in enumerate(candidates, 1)}


def _thumb(photo, dim=THUMB_DIM) -> Image.Image:
    from .photos import open_upright

    im = open_upright(getattr(photo, "enhanced", None) or photo.path)  # what is published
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
    said = checks.said_photos(notes, candidates)
    ids = labels(candidates)
    said_rows = [f'{lab} (he said: "{said[pid]}")' for lab, pid in ids.items() if pid in said]
    hint_lines = [f"{k}: {v}" for k, v in (hints or {}).items() if v]
    parts = [
        "NOTES:\n" + notes.strip(),
        "PHOTOS (label | time | place from GPS):\n" + "\n".join(rows),
        "PLACES named in the notes near the photos: "
        + (", ".join(sorted({p.place for p in candidates if p.place})) or "none found"),
    ]
    if said_rows:
        parts.append("PICTURES HE SAYS HE TOOK (place each one):\n" + "\n".join(said_rows))
    questions = checks.asked(notes)
    if questions:
        parts.append(
            "QUESTIONS HE ASKS (answer each in a sentence or two from FACTS, stated only as "
            "FACTS state it; if FACTS do not answer one, leave it out):\n"
            + "\n".join(f'"{q}"' for q in questions)
        )
    names = checks.full_names(notes, facts)
    if names:
        parts.append(
            "FULL NAMES (NOTES name these places short; write the full name):\n"
            + "\n".join(f"{short} = {full}" for short, full in names.items())
        )
    if facts.strip():
        parts.append(
            "FACTS (settled spellings and facts for this journey; use one only where it "
            "fits what NOTES say):\n" + facts.strip()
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
    alts = {}
    for item in data.get("photo_alts") or []:
        pid = ids.get(str(item.get("photo", "")).strip().upper())
        alt = " ".join(str(item.get("alt", "")).split())
        if pid and alt:
            alts[pid] = alt[:MAX_ALT]
    facts = [
        {"fact": str(f.get("fact", "")).strip(), "source_url": str(f.get("source_url", "")).strip()}
        for f in data.get("suggested_facts") or []
        if str(f.get("fact", "")).strip() and not is_search_redirect(str(f.get("source_url", "")))
    ][:MAX_SUGGESTED_FACTS]
    return Draft(
        heading=str(data.get("heading", "")).strip(),
        paragraphs=paragraphs,
        place_line=str(data.get("place_line", "")).strip(),
        social_text=str(data.get("social_text", "")).strip(),
        country=str(data.get("country", "")).strip(),
        # "county" is the key older replies used.
        region=str(data.get("region", data.get("county", ""))).strip(),
        area=str(data.get("area", "")).strip(),
        feature=" ".join(str(data.get("feature", "")).split())[:60],
        faces=[ids.get(str(x).strip().upper(), f"?{x}") for x in data.get("faces") or []],
        alts=alts,
        suggested_facts=facts,
        backend=backend,
        usage=usage,
    )


def _parsed(text: str) -> tuple[dict | None, list[str]]:
    """The reply's JSON object and what is wrong with it ([] when nothing)."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        return None, ["the reply has no JSON object"]
    try:
        data = json.loads(text[start : end + 1])
    except ValueError as exc:
        return None, [f"the reply is not valid JSON ({exc})"]
    problems = schema_problems(data)
    return (data if not problems else None), problems


def _retry_note(problems: list[str]) -> str:
    return (
        "Your previous answer was refused: "
        + "; ".join(problems[:10])
        + ". Answer again with the whole JSON object, following every rule."
    )


def _prose_note(sentences: list[str]) -> str:
    quoted = "; ".join(f'"{s}"' for s in sentences[:10])
    return (
        "Your previous answer reads as dictated speech, not written prose: "
        + quoted
        + ". Rewrite those sentences as past-tense written prose, as a writer at a desk "
        "would, with no copied runs of his words and no narration of the moment. "
        "Answer again with the whole JSON object, following every rule."
    )


def _missing_said(data: dict, candidates, notes: str) -> list[str]:
    """Labels of pictures he says he took that the reply neither placed nor saw a
    recognisable face in."""
    ids = labels(candidates)
    seen = {
        ids.get(str(x).strip().upper())
        for x in [*(data.get("faces") or []),
                  *(x for para in data.get("paragraphs") or [] for x in para.get("photos") or [])]
    }  # fmt: skip
    said = checks.said_photos(notes, candidates)
    return [lab for lab, pid in ids.items() if pid in said and pid not in seen]


def _said_note(missing: list[str]) -> str:
    return (
        "Your previous answer left out photos he says he took: "
        + ", ".join(missing)
        + ". Place each one under the paragraph about what it shows. "
        "Answer again with the whole JSON object, following every rule."
    )


def _added_note(added) -> str:
    quoted = "; ".join(f'"{s}" (new: {", ".join(w)})' for s, w in added[:10])
    return (
        "These sentences use words his notes and facts never do: "
        + quoted
        + ". Take out anything he did not say (an action, a scene, the weather, a "
        "detail); keep a word only where it rewords what NOTES say. "
        "Answer again with the whole JSON object, following every rule."
    )


def _names_note(unnamed: list[str]) -> str:
    return (
        "Your previous answer named a place short; use its full name: "
        + ", ".join(unnamed)
        + ". Answer again with the whole JSON object, following every rule."
    )


def _problems(data: dict, candidates, notes: str, facts: str) -> dict:
    """What sends a draft back once: dictated sentences, a said picture left out, a
    sentence adding what he did not say, a place named short."""
    text = "\n".join(p.get("text") or "" for p in data["paragraphs"])
    return {
        "flagged": checks.transcribed(data["paragraphs"], notes),
        "missing": _missing_said(data, candidates, notes),
        "added": checks.added_sentences(data["paragraphs"], notes, facts),
        "unnamed": checks.unnamed_places(f"{data.get('heading', '')}\n{text}", notes, facts),
    }


def _redo_note(flagged: list[str], missing: list[str], added=(), unnamed=()) -> str:
    return " ".join(
        ([_prose_note(flagged)] if flagged else [])
        + ([_said_note(missing)] if missing else [])
        + ([_added_note(added)] if added else [])
        + ([_names_note(list(unnamed))] if unnamed else [])
    )


def _kept_warning(sentences: list[str]) -> str:
    return "still reads as dictation after one rewrite (rewrite by hand): " + " | ".join(
        sentences[:10]
    )


def _add_usage(total: dict, more: dict) -> dict:
    """Sum two attempts' usage; a cost either attempt could not price stays None."""
    for k, v in more.items():
        if k == "usd" and (v is None or (k in total and total[k] is None)):
            total[k] = None
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            total[k] = round(total.get(k, 0) + v, 5)
        else:
            total.setdefault(k, v)
    return total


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
    usage: dict = {}
    kept: tuple[dict, list[str]] | None = None
    for attempt in range(2):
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
        call = _api_usage(model, response.usage)
        spend.record_usage("journal_draft", model, call)
        _add_usage(usage, call)
        data, problems = _parsed(text)
        note = _retry_note(problems) if data is None else ""
        if data is not None:
            found = _problems(data, candidates, notes, facts)
            if not any(found.values()):
                return _draft_from(data, candidates, "api", usage)
            kept, note = (data, found["flagged"]), _redo_note(**found)
        if attempt == 0:
            content = [*content, {"type": "text", "text": note}]
    if kept:
        return _kept_draft(kept, candidates, "api", usage)
    raise RuntimeError(
        "the model's answer did not fit the journal's shape twice; nothing was written: "
        + "; ".join(problems[:5])
    )


def _api_usage(model: str, raw) -> dict:
    usage = {"input_tokens": raw.input_tokens, "output_tokens": raw.output_tokens}
    m = _MODEL_ID.match(model)
    price = PRICES.get((m.group(1), f"{m.group(2)}.{m.group(3)}")) if m else None
    usage["usd"] = (
        round(usage["input_tokens"] * price[0] / 1e6 + usage["output_tokens"] * price[1] / 1e6, 5)
        if price
        else None
    )
    return usage


def via_cli(
    notes, candidates, facts="", hints=None, run=subprocess.run, claude="claude",
    model=DRAFT_MODEL, provider="claude",
) -> Draft:  # fmt: skip
    if provider == "claude" and not shutil.which(claude) and run is subprocess.run:
        raise RuntimeError("claude-cli backend: the claude command is not on PATH")
    usage: dict = {}
    retry = ""
    kept: tuple[dict, list[str]] | None = None
    for attempt in range(2):
        text, used = _cli_once(
            notes, candidates, facts, hints, run, claude, retry, model, provider=provider
        )
        _add_usage(usage, used)
        data, problems = _parsed(text)
        retry = _retry_note(problems) if data is None else ""
        if data is not None:
            found = _problems(data, candidates, notes, facts)
            if not any(found.values()):
                return _draft_from(data, candidates, "claude-cli", usage)
            kept, retry = (data, found["flagged"]), _redo_note(**found)
    if kept:
        return _kept_draft(kept, candidates, "claude-cli", usage)
    raise RuntimeError(
        "claude -p's answer did not fit the journal's shape twice; nothing was written: "
        + "; ".join(problems[:5])
    )


def draft_data(draft: Draft, candidates) -> dict:
    """The model-reply shape of ``draft`` (the inverse of ``_draft_from``), so a later run
    can re-check it and keep its sentences as they were."""
    inv = {pid: lab for lab, pid in labels(candidates).items()}

    def lab(pid: str) -> str:
        return inv.get(pid, pid.lstrip("?"))

    return {
        "heading": draft.heading,
        "paragraphs": [
            {"text": p["text"], "photos": [lab(x) for x in p["photos"]]} for p in draft.paragraphs
        ],
        "place_line": draft.place_line,
        "social_text": draft.social_text,
        "country": draft.country,
        "region": draft.region,
        "area": draft.area,
        "feature": draft.feature,
        "faces": [lab(x) for x in draft.faces],
        "photo_alts": [{"photo": lab(k), "alt": v} for k, v in draft.alts.items()],
        "suggested_facts": draft.suggested_facts,
    }


def _rewrite_prompt(sentences: list[str], notes: str, facts: str) -> str:
    return (
        "You tidy a traveller's own trip notes into a journal day. These sentences of the "
        "draft read as dictated speech, or use words his notes and facts never do. REWRITE "
        "ONLY THESE SENTENCES: each as one past-tense written sentence in his voice, "
        "saying only what NOTES say (a fact or spelling from FACTS may be used), keeping "
        "every number with both units. Add nothing he did not write.\n\n"
        f"NOTES:\n{notes.strip()}\n\n"
        + (f"FACTS:\n{facts.strip()}\n\n" if facts.strip() else "")
        + 'Answer with the JSON object only: {"sentences": [{"old": <the sentence as given>, '
        '"new": <its rewrite>}, ...]}\n\nSENTENCES_JSON:'
        + json.dumps(sentences, ensure_ascii=False)
    )


def rewrite_sentences(
    sentences: list[str], notes: str, facts: str = "", *, backend: str, client=None,
    run=subprocess.run, claude="claude", model=None, provider="claude",
) -> dict[str, str]:  # fmt: skip
    """One model call: ``{old sentence: new sentence}`` for ``sentences`` only. A
    sentence the reply does not return is left out of the answer (the caller keeps it)."""
    prompt = _rewrite_prompt(sentences, notes, facts)
    if backend == "api":
        model = model or os.environ.get(MODEL_ENV, "").strip()
        if not model:
            raise RuntimeError(f"the api backend needs {MODEL_ENV} set to a Haiku model id")
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        response = client.messages.create(
            model=model, max_tokens=4000, messages=[{"role": "user", "content": prompt}]
        )
        text = next(b.text for b in response.content if b.type == "text")
        spend.record_usage("journal_draft", model, _api_usage(model, response.usage))
    else:
        text, _ = _cli_once(
            "",
            [],
            "",
            None,
            run,
            claude,
            "",
            model or DRAFT_MODEL,
            prompt=prompt,
            provider=provider,
            schema=SENTENCES_SCHEMA,
        )
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return {}
    if schema_problems(data, SENTENCES_SCHEMA, "rewrite"):  # a list, or the wrong keys: no rewrite
        return {}
    items = data["sentences"]
    wanted = set(sentences)
    return {
        i["old"]: " ".join(i["new"].split())
        for i in items
        if isinstance(i, dict) and i.get("old") in wanted and str(i.get("new", "")).strip()
    }


def _kept_draft(kept, candidates, backend: str, usage: dict) -> Draft:
    """The last draft that fit the shape, kept (not blocked) with a warning."""
    data, flagged = kept
    draft = _draft_from(data, candidates, backend, usage)
    if flagged:  # a said photo still left out is warned by checks.check
        draft.warnings.append(_kept_warning(flagged))
    return draft


def _cli_once(
    notes, candidates, facts, hints, run, claude, retry: str, model: str = DRAFT_MODEL,
    prompt: str | None = None, provider: str = "claude", schema: dict | None = None,
) -> tuple[str, dict]:  # fmt: skip
    with tempfile.TemporaryDirectory(prefix="journal-day-") as tmp:
        sheet = None
        if prompt is None:  # a sentence rewrite sends its own words and no photos
            sheet = Path(tmp) / "photos.jpg"
            contact_sheet(candidates).save(sheet, "JPEG", quality=85)
            prompt = (
                SYSTEM
                + f"\n\nThe photos are one contact sheet at {sheet}; each tile is labelled P1, P2, ... top-left. "
                "Read it, then answer.\n\nThe JSON object has exactly these keys: "
                + json.dumps(SCHEMA["properties"])
                + "\n\n"
                + brief(notes, candidates, facts, hints)
                + (f"\n\n{retry}" if retry else "")
            )
        if provider != "claude":  # the contact sheet (if any) rides along as an image
            reply = llm_cli.run_prompt(
                "journal_draft", prompt, provider, run=run, cwd=tmp,
                images=[sheet] if sheet else [], timeout=600, schema=schema or SCHEMA,
            )  # fmt: skip
            return reply.text, dict(reply.usage or {})
        proc = run(
            [
                claude,
                "-p",
                prompt,
                "--model",
                model,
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
    try:
        envelope = json.loads(proc.stdout)
    except (TypeError, ValueError):
        envelope = None
    if not isinstance(envelope, dict):
        envelope = None
    if envelope is not None:
        usage = {"usd": envelope.get("total_cost_usd"), **(envelope.get("usage") or {})}
        spend.record_usage("journal_draft", model, usage)
    if proc.returncode != 0 or envelope is None or envelope.get("is_error"):
        # --output-format json puts the reason in stdout's envelope, not stderr
        why = (str(envelope.get("result") or "") if envelope else "") or proc.stderr.strip()
        if envelope is None:
            spend.not_counted(
                "journal_draft", f"claude -p exit {proc.returncode} with no JSON reply"
            )
        raise RuntimeError(f"claude -p failed ({proc.returncode}): {why[:300]}")
    return str(envelope.get("result", "")).strip(), usage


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
    from .photos import in_capture_order

    hints = hints or {}
    lines = add_units(notes.strip()).replace("\r\n", "\n").split("\n")
    heading = ""
    if lines and lines[0].startswith("#"):
        heading = lines.pop(0).lstrip("#").strip()
    paras = [p.strip() for p in "\n".join(lines).split("\n\n") if p.strip()]
    in_time = in_capture_order(candidates)
    out, marked = _placed_by_markers(paras, in_time)
    pick_note = "the notes' [photo N] line (photo N is the Nth candidate in time order)"
    if not marked:
        pick_note = (
            f"one of the {MAX_PHOTOS} best candidates by score, spread through the "
            "paragraphs in time order (the notes mark no photos)"
        )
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
        country=hints.get("country", ""),
        region=hints.get("region") or hints.get("county", ""),
        area=hints.get("area", ""),
        backend="none",
        pick_note=pick_note,
    )
