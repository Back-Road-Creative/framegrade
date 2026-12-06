"""Disk cache of resolver answers, keyed by the rounded point and the data version.

One small JSON file per (point, data version), written atomically, so a second run, a
resume or another process gets the identical answer without asking any source, and a
change of data (a new boundary map, a new gazetteer file, a new resolver version) never
reuses an answer made from the old data. A definitive unknown is cached too; a transient
one (a live source failed) is not.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Optional

from .geo import round_key


class PlaceCache:
    def __init__(self, directory: Optional[Path]):
        self.directory = Path(directory) if directory else None

    def _path(
        self, kind: str, lat: float, lon: float, version: str, extra: str = ""
    ) -> Optional[Path]:
        if self.directory is None:
            return None
        rlat, rlon = round_key(lat, lon)
        key = f"{kind}|{rlat:.5f},{rlon:.5f}|{version}|{extra}"
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.directory / kind / digest[:2] / f"{digest}.json"

    def get(
        self, kind: str, lat: float, lon: float, version: str, extra: str = ""
    ) -> Optional[dict]:
        path = self._path(kind, lat, lon, version, extra)
        if path is None or not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def put(
        self, kind: str, lat: float, lon: float, version: str, value: dict, extra: str = ""
    ) -> None:
        path = self._path(kind, lat, lon, version, extra)
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(value, fh, sort_keys=True)
            os.replace(tmp, path)
        except OSError:
            # A cache that cannot be written only costs a recompute; the answer stands.
            return
