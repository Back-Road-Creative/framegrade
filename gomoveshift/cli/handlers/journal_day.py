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
    from ...journal_day import used_media as um

    notes = Path(args.notes).read_text(encoding="utf-8")
    facts = Path(args.facts).read_text(encoding="utf-8") if args.facts else ""
    out = Path(args.out) if args.out else Path(args.photos).parent / f"journal-day-{args.day}"
    hints = {
        "heading": args.heading or "",
        "place": args.place or "",
        "county": args.county or "",
        "area": args.area or "",
    }
    ledger = None if args.no_used_ledger else um.UsedMedia(args.used_ledger)
    try:
        result = _build(build, args, notes, out, facts, hints, ledger)
    finally:
        if ledger is not None:
            ledger.close()
    return _report(build, site, args, out, result)


def _build(build, args, notes, out, facts, hints, ledger):
    return build.run(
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
        used=ledger,
    )


def _report(build, site, args, out, result) -> int:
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


def cmd_used_media(args, config=None) -> int:
    """``gomoveshift used-media add|check|forget|list``: the used-photo ledger."""
    from ...journal_day import photos as ph
    from ...journal_day import used_media as um

    if args.action in ("add", "check") and not args.folder:
        print(f"ERROR: used-media {args.action} needs a photos folder")
        return 2
    if args.action in ("add", "forget") and not args.use.strip():
        print(f"ERROR: used-media {args.action} needs --use (where the photos went)")
        return 2
    with um.UsedMedia(args.ledger) as ledger:
        if args.action == "add":
            added, notes = ledger.record_folder(
                args.folder, args.use, getattr(args, "originals", None)
            )
            for note in notes:
                print(f"warning: {note}")
            print(f"recorded {added} photo(s) as {args.use} in {ledger.path}")
            return 0
        if args.action == "forget":
            print(f"removed {ledger.forget(args.use)} row(s) for {args.use}")
            return 0
        if args.action == "list":
            for u in ledger.uses():
                print(f"{u.recorded_at}\t{u.use}\t{u.source}")
            return 0
        used = unused = 0
        for path in ph.list_photos(args.folder):
            photo = ph.measure(path)
            hit = ledger.match(photo.phash, photo.taken)
            if hit:
                used += 1
                print(f"used\t{path.name}\t{hit.use}")
            else:
                unused += 1
                print(f"unused\t{path.name}")
        print(f"{unused} unused, {used} already used")
        return 0
