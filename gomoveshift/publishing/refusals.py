"""One shape for "everything wrong, with the fix for each", shared by the commands that
refuse a reel (``day-reels render-clip``, ``enqueue-asset``).

A command used to stop at its first refusal, so a reel with four faults took four runs
(2026-12-08: a hand trim with no render receipt, a quote with no source page, a lyric
page that blocked the fetcher, a CPU render that outlived its timeout). Each command now
collects every fault it can know before it does any work, refuses once with the whole
list, and offers ``--check`` to print that list (or ``ready``) and stop.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List

#: ``--check`` exit codes: nothing to fix, or something to fix.
EXIT_READY = 0
EXIT_FAULTS = 2

#: ``Fault.kind`` of a platform length/size limit (``platform_limits``): the queue alerts on it.
LIMIT = "limit"


@dataclass(frozen=True)
class Fault:
    """One thing that would refuse the reel, and what to do about it."""

    what: str
    fix: str
    kind: str = "other"
    #: The exit code a refusing run returns for this fault (``--check`` always returns 2).
    code: int = 1

    def line(self) -> str:
        return f"{self.what} -- fix: {self.fix}"


def lines(faults: Iterable[Fault]) -> List[str]:
    return [fault.line() for fault in faults]


def summary(faults: List[Fault]) -> str:
    """All the faults as one message (the text of the single refusal)."""
    if len(faults) == 1:
        return faults[0].line()
    return f"{len(faults)} refusals: " + "; ".join(
        f"({i}) {fault.line()}" for i, fault in enumerate(faults, 1)
    )
