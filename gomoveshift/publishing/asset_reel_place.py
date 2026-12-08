"""The place gate for a standalone asset going out as a reel (``queue enqueue-asset``).

A reel carries a place line from the clip's own GPS plus the site text
(``ffmpeg_filters.WEBSITE_TEXT``), and is refused when the county is unknown
(owner, 2026-12-07). A day reel proves this in ``day_reels.required_text_problems``.
An asset has no such render, so the only proof is a drive's own record of the exact
file, and nothing here supplies a county or the site text from a list:

- the drive's ``<project>_publish_plan.json`` / ``_publish_preview.json`` entry for the
  file names the county its GPS voted (``sampled_regions``);
- the drive's ``shorts_ost_audit_<date>.json`` entry for the same Short (rank and parent
  LF) records the burned place line (``ost_text``), the clip's GPS ``regions`` and
  ``place_source``. Only ``clip_gps`` is a place the clip measured: a Short rendered with
  the placeless label, a bracket label or an inherited label is refused;
- the site text is burned into every drive Short longer than
  ``ffmpeg_filters.WEBSITE_CTA_MIN_SHORT_SECONDS`` (``build_ost_filter``).

- a standalone phone reel (``day-reels render-clip``) has no drive: its
  ``<name>.receipt.json`` beside the file, bound to the file by ``output_sha256``, records
  ``place_shown``, the county ``day_reels.checked_place`` found from the clip's own GPS
  (empty when none was found, since nothing is burned then), and the render burns the
  site text (``day_reels.burn_site_text``).

No override: no measured county, no reel. Run before anything is written or queued.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional, Tuple

from ..pipeline.ffmpeg_filters import WEBSITE_CTA_MIN_SHORT_SECONDS, WEBSITE_TEXT


def drive_short_entry(media_path) -> Tuple[Optional[dict], Optional[Path]]:
    """``(entry, plan_path)`` of the drive record of this exact file, ``(None, None)`` when
    it is not one of a drive's Shorts (``<project>/shorts/lf_NN/``) or the drive wrote no
    entry for it. The plan is ``<project>/<project>_publish_plan.json`` or, for a run that
    wrote none, ``_publish_preview.json``."""
    media = Path(str(media_path))
    if media.parent.parent.name != "shorts":
        return None, None
    project = media.parents[2]
    for suffix in ("publish_plan", "publish_preview"):
        doc_path = project / f"{project.name}_{suffix}.json"
        try:
            doc = json.loads(doc_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for entry in doc.get("shorts") or []:
            path = (entry.get("media") or {}).get("path")
            if path and Path(path) == media:
                return entry, doc_path
    return None, None


def _audit_entry(media: Path, entry: dict, plan_path: Path) -> Optional[dict]:
    """The Short's ``shorts_ost_audit_<date>.json`` row: its rank and parent LF."""
    from .place_label_gate import _RANK_RE, stage_dir_candidates

    found = _RANK_RE.search(media.name)
    if not found:
        return None
    rank, date = int(found.group(1)), str(entry.get("recording_date") or "")
    for stages in stage_dir_candidates(plan_path.parent.name, str(plan_path)):
        try:
            audit = json.loads((stages / f"shorts_ost_audit_{date}.json").read_text("utf-8"))
        except (OSError, ValueError):
            continue
        for row in audit.get("shorts") or []:
            if row.get("rank") == rank and row.get("parent_lf_index") == entry.get("lf_index"):
                return row
    return None


def _standalone_receipt_problem(media: Path, sha256: str) -> Optional[str]:
    """Why this file's own standalone-reel receipt does not prove a place line, ``None`` when
    it does; ``"absent"`` when there is no receipt for this exact file."""
    from .day_reels import STANDALONE_RECEIPT_SCHEMA

    try:
        receipt = json.loads(media.with_name(f"{media.stem}.receipt.json").read_text("utf-8"))
    except (OSError, ValueError):
        return "absent"
    if (
        not isinstance(receipt, dict)
        or receipt.get("schema") != STANDALONE_RECEIPT_SCHEMA
        or receipt.get("output_sha256") != sha256
    ):
        return "absent"
    if not str(receipt.get("place_shown") or "").strip():
        return f"{media.name}: no measured county (its render receipt shows no place line)"
    return None


def reel_place_problem(media_path, duration_seconds: float, sha256: str = "") -> Optional[str]:
    """Why this file may not go out as a reel, ``None`` when its record proves a measured
    county place line and the site text."""
    media = Path(str(media_path))
    entry, plan_path = drive_short_entry(media)
    if entry is None or plan_path is None:
        problem = _standalone_receipt_problem(media, sha256)
        if problem != "absent":
            return problem
        return (
            f"{media.name} has no record: no drive publish plan or preview entry for this exact "
            "file and no standalone render receipt bound to it, so nothing proves its burned "
            "place line and site text (a reel needs a place line from the clip's GPS and "
            "the site text)"
        )
    regions = [str(r) for r in entry.get("sampled_regions") or () if str(r).strip()]
    if not regions:
        return f"{media.name}: no measured county (its drive record has no GPS-voted region)"
    row = _audit_entry(media, entry, plan_path)
    if row is None:
        return (
            f"{media.name}: its drive's shorts_ost_audit_{entry.get('recording_date')}.json "
            "entry is missing, so the burned place line is unproven"
        )
    source = row.get("place_source")
    if source != "clip_gps":
        return (
            f"{media.name}: no measured county on screen; the drive burned its place line from "
            f"{source!r}, not the clip's own GPS (a placeless or inherited label)"
        )
    if not str(row.get("ost_text") or "").strip() or not any(
        str(r).strip() for r in row.get("regions") or ()
    ):
        return f"{media.name}: no measured county; the drive's audit has no place line or region"
    if float(duration_seconds) <= WEBSITE_CTA_MIN_SHORT_SECONDS:
        return (
            f"{media.name} runs {float(duration_seconds):g} s, too short for the drive to have "
            f"burned {WEBSITE_TEXT!r}"
        )
    return None
