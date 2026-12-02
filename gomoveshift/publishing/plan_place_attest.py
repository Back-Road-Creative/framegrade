"""Back a GPS-less drive's queued Shorts with a bracket record a person vouched for.

2026-12-01, the Sep 19 2025 Clonakilty drive: its camera recorded no fix, so its seven
Shorts named only "Ireland" and were held before upload. The trip's own day tracks bracket
the footage: the Sep 17 track ends at the base by Clonakilty, the Sep 19 track starts at
Ballymackean by Kinsale, both in County Cork, 43.8 h apart. That is past the 36 h a county
needs (a day off the track sits between them), so ``--bracket-gpx`` names no county. Joe
gave his word for the gap: the morning started around Clonakilty, between the two.

:func:`attest_bracket_place` records exactly that and nothing more. It computes the bracket
from the two GPX files with ``resolve_bracket_route(..., attestation=...)`` (the label is
the geocoder's, never typed; a person's word stretches only a county or state, only up to
``ATTESTED_MAX_GAP_H``), then writes the record where a render with ``--bracket-gpx``
would have put it: each parent LF sidecar's ``drive_text_inputs.bracket_route``, and each
Short's ``sampled_regions`` as ``[label]``. The Shorts' text is then rebuilt by
``queue sync-bracket-short-text`` (the generator's words, the Short review re-run).

Refuses (writes nothing) when: the plan is not valid; an LF sidecar is unreadable or
already holds a different valid bracket record (the one it replaces is the unattested
country record over the same two fixes, which a ``--bracket-gpx`` render wrote); any Short
of those LFs has a route record or a measured region other than the bracket's own country
(a Short with real clip GPS keeps its own place); the bracket refuses; or it names neither
a county nor a state. Each file it replaces is first copied beside itself as
``<name>.pre-attest``. Dry run unless ``apply``.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from .plan_io import load_publish_plan


class AttestRefusedError(ValueError):
    """Nothing was written: the reason says which rule held it back."""


@dataclass
class AttestResult:
    record: dict
    lf_sidecars: List[str] = field(default_factory=list)
    shorts: List[Tuple[str, int, List[str], List[str]]] = field(default_factory=list)
    written: bool = False


def _lf_path(plan_dir: Path, project: str, lf_index: int) -> Path:
    return plan_dir / f"{project}_lf{lf_index:02d}_youtube.json"


def _fix(end: object) -> Optional[Tuple[float, float, float]]:
    try:
        return (float(end["lat"]), float(end["lon"]), float(end["ts"]))  # type: ignore[index]
    except (KeyError, TypeError, ValueError):
        return None


def _same_bracket_country_record(existing: dict, record: dict, country: str) -> bool:
    """True when ``existing`` is the unattested country record over the same two fixes.

    A render with ``--bracket-gpx`` writes that record when the gap is past the county cap
    (the live Clonakilty LF held "Ireland" so). The word stretches exactly that bracket to
    its county, so it may replace it. The fixes are compared by place and time, not by GPX
    path, since the day tracks were renamed after that render. Any other record refuses."""
    if existing.get("level") != "country" or existing.get("attestation"):
        return False
    if str(existing.get("label") or "").strip().casefold() != country:
        return False
    pairs = [(_fix(existing.get(end)), _fix(record.get(end))) for end in ("before", "after")]
    return all(old is not None and old == new for old, new in pairs)


def _write_json(path: Path, data: dict, *, check: Optional[Callable[[Path], object]] = None):
    tmp = path.with_name(path.name + ".attest-tmp")
    tmp.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    try:
        if check is not None:
            check(tmp)
    except Exception:
        tmp.unlink()
        raise
    return tmp


def attest_bracket_place(
    sidecar: Path,
    *,
    before_gpx: Path,
    after_gpx: Path,
    geocode_fn: Callable[[float, float], Optional[dict]],
    authorized_by: str,
    statement: str,
    lf_indexes: Optional[Iterable[int]] = None,
    now: Optional[datetime] = None,
    apply: bool = False,
) -> AttestResult:
    """See the module docstring."""
    from gomoveshift.pipeline.bracket_route import (
        ATTESTABLE_LEVELS,
        BracketRouteRefusedError,
        bracket_record_valid,
        resolve_bracket_route,
    )

    if not (authorized_by or "").strip() or not (statement or "").strip():
        raise AttestRefusedError("--authorized-by and --statement must both be non-empty")
    sidecar = Path(sidecar)
    load_publish_plan(sidecar)  # the input must already be a valid plan
    raw = json.loads(sidecar.read_text(encoding="utf-8"))
    wanted = {int(i) for i in lf_indexes} if lf_indexes else None
    lfs: Dict[Tuple[str, int], List[int]] = {}
    for pos, s in enumerate(raw["shorts"]):
        key = (s["project_name"], int(s["lf_index"]))
        if wanted is None or key[1] in wanted:
            lfs.setdefault(key, []).append(pos)
    if not lfs:
        raise AttestRefusedError("no Shorts in the plan for the LF(s) asked for")

    sides: Dict[Tuple[str, int], dict] = {}
    for key in lfs:
        path = _lf_path(sidecar.parent, *key)
        try:
            sides[key] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise AttestRefusedError(f"LF sidecar {path.name} unreadable: {exc}") from exc
    for pos in (p for ps in lfs.values() for p in ps):
        s = raw["shorts"][pos]
        if (s.get("route_record") or {}).get("bins"):
            raise AttestRefusedError(
                f"{s['project_name']}#{s['short_index']} has a route record: its clip GPS "
                "names its place"
            )

    dates = sorted({str(raw["shorts"][p]["recording_date"]) for ps in lfs.values() for p in ps})
    at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    try:
        route = resolve_bracket_route(
            Path(before_gpx),
            Path(after_gpx),
            geocode_fn=geocode_fn,
            footage_dates=dates,
            attestation={"by": authorized_by.strip(), "statement": statement.strip(), "at": at},
        )
    except BracketRouteRefusedError as exc:
        raise AttestRefusedError(f"bracket refused: {exc}") from exc
    if route.level not in ATTESTABLE_LEVELS:
        raise AttestRefusedError(
            f"the bracket names {route.label!r} ({route.level}); this records only a county "
            "or state"
        )
    record = route.to_record()
    country = str((route.before_place or {}).get("country") or "").strip().casefold()

    result = AttestResult(record=record)
    new_raw = copy.deepcopy(raw)
    new_sides: Dict[Tuple[str, int], dict] = {}
    for key, positions in lfs.items():
        existing = (sides[key].get("drive_text_inputs") or {}).get("bracket_route")
        if (
            bracket_record_valid(existing)
            and existing != record
            and not _same_bracket_country_record(existing, record, country)
        ):
            raise AttestRefusedError(
                f"LF sidecar {_lf_path(sidecar.parent, *key).name} already holds the bracket "
                f"{existing.get('label')!r}"
            )
        for pos in positions:
            s = raw["shorts"][pos]
            regions = [str(r).strip() for r in s.get("sampled_regions") or []]
            if any(r.casefold() != country for r in regions):
                raise AttestRefusedError(
                    f"{s['project_name']}#{s['short_index']} has measured region(s) "
                    f"{regions!r}: only a Short whose regions are none or the bracket's own "
                    f"country ({country!r}) takes the bracket label"
                )
            new_raw["shorts"][pos]["sampled_regions"] = [record["label"]]
            result.shorts.append(
                (s["project_name"], int(s["short_index"]), regions, [record["label"]])
            )
        side = copy.deepcopy(sides[key])
        side.setdefault("drive_text_inputs", {})["bracket_route"] = record
        new_sides[key] = side
        result.lf_sidecars.append(_lf_path(sidecar.parent, *key).name)

    plan_tmp = _write_json(sidecar, new_raw, check=load_publish_plan)
    side_tmps = {
        key: _write_json(_lf_path(sidecar.parent, *key), side) for key, side in new_sides.items()
    }
    if not apply:
        plan_tmp.unlink()
        for tmp in side_tmps.values():
            tmp.unlink()
        return result
    # copyfile, not copy2: the output drive is a drvfs mount whose files all show the
    # pipeline user as owner, so copying their mode and times as anyone else is EPERM.
    for key, tmp in side_tmps.items():
        path = _lf_path(sidecar.parent, *key)
        shutil.copyfile(path, path.with_name(path.name + ".pre-attest"))
        os.replace(tmp, path)
    shutil.copyfile(sidecar, sidecar.with_name(sidecar.name + ".pre-attest"))
    os.replace(plan_tmp, sidecar)
    result.written = True
    return result
