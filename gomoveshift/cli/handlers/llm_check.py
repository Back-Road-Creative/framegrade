"""``gomoveshift llm-check <writer> --json``: is this writer free to call right now?

Prints one JSON line (see :mod:`gomoveshift.llm_guard`); exit 0 when ready, 76 when not.
"""

from __future__ import annotations


def cmd_llm_check(args, config=None) -> int:
    from ... import llm_guard

    result = llm_guard.check(args.writer)
    print(llm_guard.line(result))
    return 0 if result["ready"] else llm_guard.EXIT_WRITER_WAIT
