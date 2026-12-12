"""Research the day before the draft: name what the notes only describe.

The traveller's notes say "the waterfall" or "a large piece of wood with carvings";
the gazetteer rarely has either. One ``claude -p`` call with web search reads the
notes and the photos' GPS points, finds the proper name of each unnamed landmark and
tries to identify each object the notes say they do not know. Every fact carries a
public https page that states it. What no source identifies comes back as an
``unidentified`` marker, which tells the draft not to name or explain it.

A failure here (no ``claude`` command, an error, an answer that is not JSON) is a
warning from the caller; research never blocks the run. Uses the Max plan through
``claude -p`` only, never an API key.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass

from .. import llm_cli, spend
from . import ai

KINDS = ("place-name", "identification", "context")
UNIDENTIFIED = "unidentified:"
MODEL = "sonnet"
TOOLS = "WebSearch,WebFetch"
MAX_POINTS = 12

_SCHEMA = {
    "type": "object",
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "source_url": {"type": "string"},
                    "kind": {"type": "string"},
                    "name": {"type": "string"},
                },
                "required": ["text", "source_url", "kind"],
            },
        }
    },
    "required": ["facts"],
}


@dataclass(frozen=True)
class Fact:
    text: str
    source_url: str
    kind: str  # "place-name" | "identification" | "context"
    name: str = ""  # place-name: the proper name
    lat: float | None = None
    lon: float | None = None

    @property
    def unidentified(self) -> bool:
        return self.kind == "identification" and self.text.lower().startswith(UNIDENTIFIED)

    def as_dict(self) -> dict:
        return {
            "text": self.text,
            "source_url": self.source_url,
            "kind": self.kind,
            "name": self.name,
            "lat": self.lat,
            "lon": self.lon,
        }


def prompt(notes: str, points, names) -> str:
    pts = "\n".join(f"- {lat:.5f}, {lon:.5f}" for lat, lon in list(points)[:MAX_POINTS])
    return (
        "You research one day of a traveller's journal before it is written. Use web search.\n"
        '1. For every landmark the NOTES mention without its proper name ("the waterfall", '
        '"the pass", "the beach"), use the GPS POINTS (where his photos were taken) to find '
        'its proper name. Give a fact of kind "place-name" with "name" (the proper name), '
        '"text" (one sentence), and "lat" and "lon" as numbers when the source or a map '
        "gives them.\n"
        "2. For every object the notes say they do not know or cannot identify, try to identify "
        'it: a fact of kind "identification".\n'
        '3. Anything else a reader would want, at most 3 facts of kind "context".\n'
        'Every fact has "source_url", a public https page that states it. Never assert what '
        "something is without such a page. If no source identifies something, give a fact of "
        'kind "identification" with text "unidentified: <what>" and source_url "".\n'
        'Answer with one JSON object only: {"facts": [{"text", "source_url", "kind", '
        '"name", "lat", "lon"}]}.\n\n'
        f"GAZETTEER NAMES NEAR THE NOTES: {', '.join(names) or 'none'}\n\n"
        f"GPS POINTS (lat, lon):\n{pts or '- none'}\n\nNOTES:\n{notes}\n"
    )


def _number(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if low <= value <= high else None


def parse(text: str, warnings: list[str] | None = None) -> list[Fact]:
    """The facts in a reply. Raises ``ValueError`` when it is not the right shape;
    drops a fact with no https source (but keeps the unidentified marker). Facts dropped
    for a search-redirect source add one line to ``warnings``."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("the reply has no JSON object")
    try:
        data = json.loads(text[start : end + 1])
    except ValueError as exc:
        raise ValueError(f"the reply is not valid JSON ({exc})") from exc
    problems = ai.schema_problems(data, _SCHEMA, "research")
    if problems:
        raise ValueError("; ".join(problems[:5]))
    facts: list[Fact] = []
    redirects = 0
    for f in data["facts"]:
        kind, body, url = f["kind"], f["text"].strip(), f["source_url"].strip()
        if kind not in KINDS or not body:
            continue
        marker = kind == "identification" and body.lower().startswith(UNIDENTIFIED)
        if marker:
            url = ""
        elif not ai._is_https_page(url):
            redirects += ai.is_search_redirect(url)
            continue
        name = str(f.get("name") or "").strip() if kind == "place-name" else ""
        lat, lon = _number(f.get("lat"), -90, 90), _number(f.get("lon"), -180, 180)
        if lat is None or lon is None:
            lat = lon = None
        facts.append(Fact(body, url, kind, name, lat, lon))
    if redirects and warnings is not None:
        warnings.append(f"research: {redirects} facts dropped (search-redirect source, not a page)")
    return facts


def research(
    notes, photo_gps_points, nearby_gazetteer_names, run=subprocess.run, claude="claude",
    provider="claude", warnings=None,
):  # fmt: skip
    """The day's researched facts. Raises ``RuntimeError`` on a CLI failure and
    ``ValueError`` on an answer that is not the right shape."""
    if provider != "claude":  # Gemini or ChatGPT: one call, recorded by llm_cli
        text = llm_cli.run_prompt(
            "journal_research",
            prompt(notes, photo_gps_points, nearby_gazetteer_names),
            provider,
            run=run,
            web=True,
            schema=_SCHEMA,
            timeout=300 if provider == "antigravity" else 900,
        ).text
        return parse(text, warnings)
    if not shutil.which(claude) and run is subprocess.run:
        raise RuntimeError("research: the claude command is not on PATH")
    proc = run(
        [
            claude,
            "-p",
            prompt(notes, photo_gps_points, nearby_gazetteer_names),
            "--model",
            MODEL,
            "--output-format",
            "json",
            "--allowedTools",
            TOOLS,
            "--max-turns",
            "12",
        ],
        capture_output=True,
        text=True,
        timeout=900,
    )
    try:
        envelope = json.loads(proc.stdout)
    except (TypeError, ValueError):
        envelope = None
    if not isinstance(envelope, dict):
        envelope = None
    if envelope is not None:
        usage = {"usd": envelope.get("total_cost_usd"), **(envelope.get("usage") or {})}
        spend.record_usage("journal_research", MODEL, usage)
    else:
        spend.not_counted(
            "journal_research", f"claude -p exit {proc.returncode} with no JSON reply"
        )
    if proc.returncode != 0 or envelope is None or envelope.get("is_error"):
        why = (str(envelope.get("result") or "") if envelope else "") or (proc.stderr or "").strip()
        raise RuntimeError(f"claude -p failed ({proc.returncode}): {why[:300]}")
    return parse(str(envelope.get("result", "")), warnings)


def facts_text(facts) -> str:
    """The facts as the draft receives them (appended to FACTS)."""
    lines = []
    for f in facts:
        if f.unidentified:
            what = f.text[len(UNIDENTIFIED) :].strip()
            lines.append(f"Do not name or explain {what}: no source identifies it.")
        else:
            lines.append(f"{f.text} (source: {f.source_url})")
    return "\n".join(lines)


def markdown(facts) -> str:
    """``research-facts.md``: one bullet per fact with its source."""
    if not facts:
        return "# Research facts\n\nNothing found.\n"
    rows = [
        f"- [{f.kind}] {f.text} (source: {f.source_url or 'none: no source identifies it'})"
        for f in facts
    ]
    return "# Research facts\n\n" + "\n".join(rows) + "\n"


def note_places(facts) -> list:
    """Place-name facts that carry coordinates, as note places for ``places.assign``."""
    from .places import Place

    return [
        Place(f.name, f.lat, f.lon)
        for f in facts
        if f.kind == "place-name" and f.name and f.lat is not None
    ]
