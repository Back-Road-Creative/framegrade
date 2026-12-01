"""Finals-only resume must ignore a short file that the day's last render did not write.

Incident (Galley Head, 2026-12-01): ``day_2025-09-20/shorts/short_13.mp4`` was left over from a
2026-11-22 run, byte-identical to the 2026-11-25 run's ``short_14.mp4``. The 11-25 run wrote 14
shorts (ranks 1-12, 14, 15) and its ``shorts_ost_audit_<date>.json`` sidecar listed only those.
The resume globbed 15 files, the sidecar could not cover rank 13, ``short_ranges`` came back
empty, and the multi-LF attribution guard failed the whole drive. Shipping the orphan would also
have published a duplicate Short.

The sidecar is the record of what the last render produced, so a short file it does not list is
stale: drop it (and say so) rather than fail the drive or publish it.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from gomoveshift.pipeline.drive_phases.phase_bc_day_first import (
    _reconstruct_day_artifacts_from_disk,
)

DATE = "2025-09-20"


def _day(tmp_path: Path, short_numbers: list[int]) -> Path:
    day_dir = tmp_path / "_stages" / f"day_{DATE}"
    (day_dir / "regular_lfs").mkdir(parents=True)
    (day_dir / "shorts").mkdir()
    for i in (1, 2):
        (day_dir / "regular_lfs" / f"lf_{i:02d}.mp4").write_bytes(b"lf")
    for n in short_numbers:
        (day_dir / "shorts" / f"short_{n:02d}.mp4").write_bytes(b"short")
    return day_dir


def _sidecar(day_dir: Path, ranks: list[int]) -> None:
    payload = {
        "date": DATE,
        "shorts": [{"rank": r, "start_sec": r * 100.0, "end_sec": r * 100.0 + 30.0} for r in ranks],
    }
    (day_dir.parent / f"shorts_ost_audit_{DATE}.json").write_text(json.dumps(payload))


def test_a_short_file_missing_from_the_sidecar_is_dropped_and_named(tmp_path, caplog):
    day_dir = _day(tmp_path, [1, 2, 3])
    _sidecar(day_dir, [1, 3])

    with caplog.at_level(logging.WARNING):
        art = _reconstruct_day_artifacts_from_disk(date=DATE, master_path=None, day_dir=day_dir)

    assert [p.name for p in art.short_paths] == ["short_01.mp4", "short_03.mp4"]
    assert [r.rank for r in art.short_ranges] == [1, 3]
    assert [r.start_sec for r in art.short_ranges] == [100.0, 300.0]
    assert "short_02.mp4" in caplog.text


def test_no_sidecar_keeps_every_short_file(tmp_path):
    day_dir = _day(tmp_path, [1, 2, 3])

    art = _reconstruct_day_artifacts_from_disk(date=DATE, master_path=None, day_dir=day_dir)

    assert [p.name for p in art.short_paths] == ["short_01.mp4", "short_02.mp4", "short_03.mp4"]
    assert art.short_ranges == []


def test_a_sidecar_listing_no_shorts_drops_nothing(tmp_path):
    day_dir = _day(tmp_path, [1, 2])
    _sidecar(day_dir, [])

    art = _reconstruct_day_artifacts_from_disk(date=DATE, master_path=None, day_dir=day_dir)

    assert [p.name for p in art.short_paths] == ["short_01.mp4", "short_02.mp4"]


def test_a_sidecar_covering_every_file_changes_nothing(tmp_path):
    day_dir = _day(tmp_path, [1, 2])
    _sidecar(day_dir, [1, 2])

    art = _reconstruct_day_artifacts_from_disk(date=DATE, master_path=None, day_dir=day_dir)

    assert [p.name for p in art.short_paths] == ["short_01.mp4", "short_02.mp4"]
    assert [r.rank for r in art.short_ranges] == [1, 2]
