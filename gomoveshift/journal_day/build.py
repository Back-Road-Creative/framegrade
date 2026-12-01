"""Orchestration: photos folder + notes -> ``<out>/`` with everything for one day.

``<out>/Day N post picks/``  01.jpg... and post.txt (what "Load from Drive" reads)
``<out>/instagram/``         the same photos, portrait ones cropped to 4:3
``<out>/captions.json``      Facebook caption + first comment, Instagram caption
``<out>/review.html``        every photo, its scores, what was kept and why
``<out>/run.json``           the same as data, the checks, and the AI cost
``<out>/day-reel-request.json``  only with a reel video id (FB + IG + YouTube)

With a used-media ledger, photos already used anywhere are left out, and the
day's exported picks are recorded in it (``journal:<trip>/day-N``).

When a check fails only ``review.html`` and ``run.json`` are written.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from PIL import Image

from . import ai, checks, places
from . import photos as ph
from . import used_media as um

PUBLISH_DIM = 2048
REEL_SCHEMA = "gms.day_reel_request/v1"
REEL_PLATFORMS = ["facebook", "instagram", "youtube"]  # every reel, every time
SITE = "https://gomoveshift.com"


@dataclass
class Result:
    out: Path
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    picks: Path | None = None
    draft: ai.Draft | None = None


def journal_url(trip: str, day: int) -> str:
    return f"{SITE}/journeys/{trip}/#day-{day}"


def journal_use(trip: str, day: int) -> str:
    """The used-media ledger's name for this day's picks."""
    return f"journal:{trip}/day-{day}"


def hashtags(county: str, area: str, more_counties=()) -> str:
    tags = ["#Ireland"]
    for c in [county, *more_counties]:
        if c and f"#County{c}" not in tags:
            tags.append(f"#County{c}")
    area_tag = re.sub(r"[^A-Za-z0-9]", "", area.replace("'s", "s"))
    if area_tag and f"#{area_tag}" not in tags:
        tags.append(f"#{area_tag}")
    return " ".join(tags)


def captions(draft: ai.Draft, trip: str, day: int) -> dict:
    tags = hashtags(draft.county, draft.area, draft.more_counties)
    body = f"{draft.place_line}\n\n{draft.social_text}".strip()
    return {
        "facebook": {
            "caption": f"{body}\n\n{tags}",
            "first_comment": f"Day {day} in full: {journal_url(trip, day)}",
        },
        "instagram": {"caption": f"{body}\n\nFull story at the link in our bio.\n\n{tags}"},
        "journal_url": journal_url(trip, day),
    }


def _place_from_gps(draft: ai.Draft, candidates, gazetteer: Path | None) -> list[str]:
    """Fill a missing county and place line from the placed photos' GPS.

    A recap day's notes often name neither. The county is the one most of the
    day's placed photos were taken in (any others go in the hashtags too); the
    place line names those counties, or just ``Ireland`` when no photo has GPS.
    Every fill is a warning, so the review page shows where it came from.
    """
    if draft.county and draft.place_line:
        return []
    by_id = {p.id: p for p in candidates}
    placed = [by_id[pid] for para in draft.paragraphs for pid in para["photos"] if pid in by_id]
    points = [p.gps for p in placed if p.gps] or [p.gps for p in candidates if p.gps]
    found = places.counties_by_gps(gazetteer, points) if gazetteer else []
    notes = []
    if not draft.county and found:
        draft.county, draft.more_counties = found[0], found[1:3]
        notes.append(f"county from the photos' GPS: {', '.join(found[:3])}")
    if not draft.place_line:
        draft.place_line = places.place_line_from(found or [c for c in [draft.county] if c])
        if found:
            source = "the photos' GPS"
        elif draft.county:
            source = "the county"
        else:
            source = "no photo GPS matched a county"
        notes.append(
            f"no place line in the notes: used {draft.place_line!r} ({source}); "
            "check it before publishing"
        )
    return notes


def post_text(draft: ai.Draft, numbering: dict[str, int]) -> str:
    """``# Heading``, then each paragraph with its ``[photo N]`` lines before the
    words that describe them (the checklist: the words after [photo N] describe it)."""
    out = [f"# {draft.heading}", ""]
    for para in draft.paragraphs:
        for pid in para["photos"]:
            out.append(f"[photo {numbering[pid]}]")
        if para["text"]:
            out.append(para["text"])
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def _crop_4_3(src: Path, dst: Path) -> None:
    im = Image.open(src)
    if im.height > im.width:
        h = int(im.width * 3 / 4)
        top = (im.height - h) // 2
        im = im.crop((0, top, im.width, top + h))
    im.save(dst, "JPEG", quality=90)


def _review(path: Path, all_photos, numbering, result: Result, cost: dict) -> None:
    rows = []
    for p in sorted(all_photos, key=lambda p: (p.taken or datetime.max, p.id)):
        if p.id in numbering:
            state = f"<b>photo {numbering[p.id]}</b>"
        elif p.used_in:
            state = f"already used: {html.escape(p.used_in)}"
        elif p.duplicate_of:
            state = f"look-alike of {html.escape(p.duplicate_of)}"
        else:
            state = "not used"
        when = p.taken.strftime("%H:%M") if p.taken else ""
        rows.append(
            f"<tr><td><img src='{html.escape(p.path.resolve().as_uri())}' loading=lazy></td>"
            f"<td>{html.escape(p.id)}<br>{when} {html.escape(p.place or '')}</td><td>{state}</td>"
            f"<td>{p.score:.2f}</td><td>{p.sharpness:.2f}</td><td>{p.exposure:.2f}</td>"
            f"<td>{p.colour:.2f}</td><td>{p.faces or ''}</td></tr>"
        )
    issues = "".join(f"<li class=e>{html.escape(e)}</li>" for e in result.errors)
    issues += "".join(f"<li>{html.escape(w)}</li>" for w in result.warnings)
    post = ""
    if result.picks:
        post = html.escape((result.picks / "post.txt").read_text(encoding="utf-8"))
    path.write_text(
        f"""<!doctype html><meta charset=utf-8><title>Journal day review</title>
<style>body{{font:15px system-ui;margin:16px}}img{{max-width:220px}}td{{padding:4px 8px;vertical-align:top}}
.e{{color:#b00;font-weight:600}}pre{{white-space:pre-wrap;background:#f4f4f4;padding:8px}}</style>
<h1>{"Blocked" if result.errors else "Ready to look over"}</h1><ul>{issues or "<li>no problems found</li>"}</ul>
<p>AI: {html.escape(json.dumps(cost))}</p><h2>post.txt</h2><pre>{post}</pre>
<h2>Photos</h2><table><tr><th></th><th>file</th><th>use</th><th>score</th><th>sharp</th><th>exposure</th>
<th>colour</th><th>faces?</th></tr>{"".join(rows)}</table>""",
        encoding="utf-8",
    )


def run(
    folder: Path,
    notes: str,
    day: int,
    out: Path,
    trip: str,
    backend: str = "none",
    facts: str = "",
    gazetteer: Path | None = None,
    hints: dict | None = None,
    limit: int = 16,
    reel_video_id: str = "",
    recording_date: str = "",
    used: um.UsedMedia | None = None,
    client=None,
    runner=None,
) -> Result:
    out.mkdir(parents=True, exist_ok=True)
    result = Result(out=out)
    measured, skipped = [], []
    for path in ph.list_photos(folder):
        try:
            measured.append(ph.measure(path))
        except Exception as exc:  # one unreadable photo must not stop the day
            skipped.append(f"{path.name}: {exc}")
    result.warnings += [f"skipped {s}" for s in skipped]
    if not measured:
        result.errors.append(f"no readable photos in {folder}")
        (out / "run.json").write_text(json.dumps({"errors": result.errors}, indent=2))
        return result

    use = journal_use(trip, day)
    if used is not None:
        n = um.mark_used(measured, used, current_use=use)
        if n:
            result.warnings.append(f"{n} photo(s) already used elsewhere were left out")
    ph.mark_duplicates(measured)
    note_places = places.places_in_notes(gazetteer, notes) if gazetteer else []
    places.assign(measured, note_places)
    candidates = ph.choose_candidates(measured, limit)

    try:
        if backend == "api":
            draft = ai.via_api(notes, candidates, facts, hints, client=client)
        elif backend == "claude-cli":
            draft = ai.via_cli(
                notes, candidates, facts, hints, **({"run": runner} if runner else {})
            )
        else:
            draft = ai.without_ai(notes, candidates, hints)
    except RuntimeError as exc:
        result.errors.append(str(exc))
        draft = None
    result.draft = draft

    numbering: dict[str, int] = {}
    if draft:
        result.warnings += _place_from_gps(draft, candidates, gazetteer)
        place_names = " ".join(p.name for p in note_places)
        place_names += "".join(f" County {c}" for c in [draft.county, *draft.more_counties] if c)
        errors, warnings = checks.check(
            draft, candidates, f"{notes}\nDay {day}", facts, place_names
        )
        result.errors += errors
        result.warnings += warnings
        for para in draft.paragraphs:
            for pid in para["photos"]:
                numbering.setdefault(pid, len(numbering) + 1)

    caps = captions(draft, trip, day) if draft else {}
    if draft and not result.errors:
        for key in ("facebook", "instagram"):
            result.errors += [
                f"{key} caption: {p}"
                for p in checks.caption_problems(caps[key]["caption"], draft.place_line)
            ]

    by_id = {p.id: p for p in measured}
    if draft and not result.errors:
        picks = out / f"Day {day} post picks"
        insta = out / "instagram"
        for d in (picks, insta):
            d.mkdir(parents=True, exist_ok=True)
            for old in d.glob("*.jpg"):
                old.unlink()
        for pid, n in numbering.items():
            target = picks / f"{n:02d}.jpg"
            ph.export_jpeg(by_id[pid].path, target, PUBLISH_DIM)
            _crop_4_3(target, insta / target.name)
            if used is not None:
                used.record(by_id[pid].phash, use, str(by_id[pid].path), by_id[pid].taken)
        (picks / "post.txt").write_text(post_text(draft, numbering), encoding="utf-8")
        (out / "captions.json").write_text(
            json.dumps(caps, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        result.picks = picks
        if reel_video_id:
            dates = sorted(p.taken for p in measured if p.taken)
            when = recording_date or (dates[0].strftime("%Y-%m-%d") if dates else "")
            reel = {
                "schema": REEL_SCHEMA,
                "video_file_id": reel_video_id,
                "caption": caps["instagram"]["caption"][:2200],
                "recording_date": when,
                "platforms": REEL_PLATFORMS,
                "journal_url": journal_url(trip, day),
            }
            (out / "day-reel-request.json").write_text(
                json.dumps(reel, indent=2, ensure_ascii=False), encoding="utf-8"
            )

    cost = draft.usage if draft else {}
    _review(out / "review.html", measured, numbering, result, {"backend": backend, **cost})
    record = {
        "day": day,
        "trip": trip,
        "backend": backend,
        "usage": cost,
        "errors": result.errors,
        "warnings": result.warnings,
        "draft": asdict(draft) if draft else None,
        "captions": caps,
        "photos": [
            {
                "id": p.id,
                "score": p.score,
                "sharpness": p.sharpness,
                "exposure": p.exposure,
                "colour": p.colour,
                "faces": p.faces,
                "taken": p.taken.isoformat() if p.taken else None,
                "gps": p.gps,
                "place": p.place,
                "duplicate_of": p.duplicate_of,
                "used_in": p.used_in,
                "candidate": p in candidates,
                "number": numbering.get(p.id),
                **p.parts,
            }
            for p in measured
        ],
    }
    (out / "run.json").write_text(
        json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return result
