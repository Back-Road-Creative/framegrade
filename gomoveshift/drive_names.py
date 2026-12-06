"""One rule for every step that picks a Drive file by its name: never guess.

Drive lets two files in one folder share a name. A step that looks a file up by name
and takes the first match (or reads them all and keeps the last) picks one of them by
chance, so the run can upload over, read or post the wrong copy. Every such step asks
:func:`ambiguous` first and refuses the item with :func:`refusal` when any name it
would pick answers to more than one file: nothing is uploaded, read or rendered for
that item, and the one message names every ambiguous name so the extra copy can be
removed by hand.

Two names are the same name when they differ only by case (and Unicode form), since
a Windows or Drive-for-desktop folder treats them as one file. With ``copies=True``
Drive's ``"name (1).jpg"`` copies count as the same name too; a step uses that only
where it treats such a copy as the same item (a request or a picks file).
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from typing import Iterable, List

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
