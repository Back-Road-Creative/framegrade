"""``gomoveshift spend [--run R | --day D | --month M] [--json]``: spend totals."""

from __future__ import annotations

import json


def cmd_spend(args, config=None) -> int:
    from ... import spend

    t = spend.totals(run=args.run, day=args.day, month=args.month)
    if args.json:
        print(json.dumps({**t, "summary": spend.summary_line(t)}))
    else:
        print(spend.summary_line(t))
    return 0
