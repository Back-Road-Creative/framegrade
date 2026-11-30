"""``gomoveshift journal-day <photos> --notes <file> --day N``: build one journal day.

Dry run by default: writes the picks folder, captions and review page under
``--out`` and publishes nothing. ``--apply`` then saves the day to the website
through the signed journal API (needs ``GMS_JOURNAL_SECRET``). Meta photo posts
are not sent from here. See ``docs/journal-day.md``.
"""

from __future__ import annotations

import os
from pathlib import Path


def cmd_journal_day(args, config=None) -> int:
    # Lazy: the CLI imports every handler at start-up.
    from ...journal_day import build, site

    notes = Path(args.notes).read_text(encoding="utf-8")
    facts = Path(args.facts).read_text(encoding="utf-8") if args.facts else ""
    out = Path(args.out) if args.out else Path(args.photos).parent / f"journal-day-{args.day}"
    hints = {
        "heading": args.heading or "",
        "place": args.place or "",
        "county": args.county or "",
        "area": args.area or "",
    }
    result = build.run(
        Path(args.photos),
        notes,
        args.day,
        out,
        args.trip,
        backend=args.ai,
        facts=facts,
        gazetteer=Path(args.gazetteer) if args.gazetteer else None,
        hints=hints,
        limit=args.candidates,
        reel_video_id=args.reel_video_id or "",
        recording_date=args.recording_date or "",
    )
    for w in result.warnings:
        print(f"warning: {w}")
    for e in result.errors:
        print(f"ERROR: {e}")
    print(f"review: {out / 'review.html'}")
    if result.errors:
        print("blocked: nothing was written for publishing")
        return 2
    print(f"ready: {result.picks}")
    if result.draft and result.draft.usage:
        print(f"ai: {result.draft.backend} {result.draft.usage}")
    if not args.apply:
        print("dry run: nothing published (add --apply to save the day to the website)")
        return 0
    client = site.JournalClient(args.origin, os.environ.get("GMS_JOURNAL_SECRET", ""))
    try:
        done = site.publish(client, args.trip, args.day, result.picks, replace=args.replace)
    except site.JournalError as exc:
        print(f"ERROR: {exc}")
        return 3
    print(
        f"website: day {args.day} saved ({done['photos']} photos): {build.journal_url(args.trip, args.day)}"
    )
    print("next: the Meta photo post with captions.json (Facebook first comment = the day link)")
    return 0
