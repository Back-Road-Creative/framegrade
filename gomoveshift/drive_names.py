"""One rule for every step that picks a Drive file by its name: never guess.

Drive lets two files in one folder share a name. A step that looks a file up by name
and takes the first match (or reads them all and keeps the last) picks one of them by
chance, so the run can upload over, read or post the wrong copy. Every such step asks
:func:`ambiguous` first and refuses the item with :func:`refusal` when any name it
would pick answers to more than one file: nothing is uploaded, read or rendered for
that item, and the one message names every ambiguous name so the extra copy can be
removed by hand.

Copies that are byte-identical (same Drive ``md5Checksum`` and ``size``) count as
one file: :func:`collapse_identical` keeps the oldest and the step carries on, so only
copies whose contents differ are refused. A copy with no ``md5Checksum`` (a
Google-native file, or a listing that did not ask for it) is never assumed identical.

Two names are the same name when they differ only by case (and Unicode form), since
a Windows or Drive-for-desktop folder treats them as one file. With ``copies=True``
Drive's ``"name (1).jpg"`` copies count as the same name too; a step uses that only
where it treats such a copy as the same item (a request or a picks file).
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections import defaultdict
from typing import Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: Drive's (and Drive for desktop's) copy mark: ``"name (1).jpg"``, ``"name (2)"``.
_COPY_MARK = re.compile(r"\s\(\d+\)(?=\.[^.\s]+$|$)")


def name_key(name: str, *, copies: bool = False) -> str:
    """The key two names share when a picker cannot tell them apart."""
    key = unicodedata.normalize("NFC", str(name)).casefold()
    return _COPY_MARK.sub("", key) if copies else key


def ambiguous(names: Iterable[str], *, copies: bool = False) -> List[List[str]]:
    """Each group of two or more ``names`` that share one :func:`name_key`, sorted.

    The same exact name listed twice is a group too (two files, one name)."""
    groups: dict = defaultdict(list)
    for name in names:
        groups[name_key(name, copies=copies)].append(str(name))
    return sorted(sorted(group) for group in groups.values() if len(group) > 1)


def refusal(where: str, groups: List[List[str]]) -> str:
    """The one message for a refused item: where, and every ambiguous name."""
    shown = "; ".join(" / ".join(group) for group in groups)
    return (
        f"{where}: refused, more than one file answers to the same name on Drive "
        f"({shown}); nothing was picked, uploaded or read. Remove the extra copy and "
        "run again."
    )


def collapse_identical(files: List[dict], where: str = "") -> Optional[Tuple[dict, List[dict]]]:
    """``(kept, extras)`` when every one of ``files`` is a byte-identical copy of the
    others, else ``None`` (the caller refuses the name).

    Identical means the same ``md5Checksum`` and the same ``size``; a copy missing
    either is never assumed identical. ``kept`` is the oldest (``createdTime``, else
    ``mod_time``), then the smallest ``id``, so every run picks the same one. The
    names and ids of ``extras`` are logged at WARNING. ``files`` must hold two or more
    dicts."""
    if len(files) < 2:
        return None
    sums = {(str(f.get("md5Checksum") or "").lower(), str(f.get("size", ""))) for f in files}
    if len(sums) != 1:
        return None
    md5, size = next(iter(sums))
    if not md5 or not size:
        return None
    ordered = sorted(
        files, key=lambda f: (str(f.get("createdTime") or f.get("mod_time") or ""), str(f["id"]))
    )
    kept, extras = ordered[0], ordered[1:]
    shown = ", ".join(f"{f.get('name', '?')} (id {f.get('id')})" for f in extras)
    logger.warning(
        "%s: %d byte-identical copies of %s (id %s); using it and ignoring the extra: %s. "
        "Delete the extras on Drive when convenient.",
        where or "Drive",
        len(files),
        kept.get("name", "?"),
        kept.get("id"),
        shown,
    )
    return kept, extras


def collapse_entries(
    entries: List[dict], among: List[dict], where: str
) -> Tuple[List[dict], List[List[str]]]:
    """``(entries, clashes)`` for a listing of ``{"name", "path"?, "id", "md5Checksum"?,
    ...}`` entries, checked over ``among`` (the part of it the step will read).

    Each name that two or more of ``among`` answer to is collapsed by
    :func:`collapse_identical`: the extras are dropped from the returned ``entries``.
    A name whose copies differ stays, and its sorted paths (else names) come back in
    ``clashes`` for :func:`refusal`."""
    by_key: dict = defaultdict(list)
    for entry in among:
        by_key[name_key(entry["name"])].append(entry)
    dropped, clashes = set(), []
    for key in sorted(by_key):
        group = by_key[key]
        if len(group) < 2:
            continue
        same = collapse_identical(group, where)
        if same is None:
            clashes.append(sorted(str(e.get("path", e["name"])) for e in group))
        else:
            dropped.update(id(e) for e in same[1])
    return [e for e in entries if id(e) not in dropped], clashes
