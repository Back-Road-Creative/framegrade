"""``gomoveshift journal-day <photos> --notes <file> --day N``: build one journal day.

Dry run by default: writes the picks folder, captions and review page under
``--out`` and publishes nothing. The usual next step is the phone journal's
"Load from Drive" and Save, because that save also starts the day's Facebook
post (Waypost: first photo, day link as first comment, phone approval).
``--apply`` saves the day straight to the website through the signed journal API
(needs ``GMS_JOURNAL_SECRET``) and starts no Facebook post. See
``docs/journal-day.md``.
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
        print(
            "dry run: nothing published. Next: put the picks folder in Drive, then "
            "Load from Drive and Save in the phone journal; that save also starts "
            "the Facebook post for your approval."
        )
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
    print(
        "note: saving this way starts no Facebook post (only the phone journal's save "
        "does); post from captions.json and the instagram/ folder by hand"
    )
    return 0
