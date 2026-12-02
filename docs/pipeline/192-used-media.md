## Used-media ledger

A journal day picks from that day's own folder, so nothing stopped a recap, a
highlight post or a later day from reusing a photo that had already gone out.
`gomoveshift/journal_day/used_media.py` remembers every used photo.

## What it stores

One sqlite row per (photo, use): the photo's 64-bit DCT pHash (the same hash as
`journal_day/photos.py`), where it went (`use`, for example
`journal:ireland-2026-11/day-12` or `recap:ireland-2026-11/southwest`), the source
path, the time recorded and the photo's capture time when known.
`PRAGMA user_version = 2`; a version 1 file gains the capture-time column in place
(its old rows have no time) and a newer file is refused.

"Used" is judged by the picture, not the bytes, with the same rule as a day's own
look-alikes:

- within 5 bits of a recorded photo, so the 2048 px no-EXIF copy in a "Day N post
  picks" folder matches the camera original it came from; or
- within 16 bits and taken within 60 s of a recorded photo, so a second shot of the
  same scene (a reframe, a step to the side) counts as used too.

The second rule needs both capture times. A posted copy has no EXIF, so a backfill
from a posted folder takes each photo's time from the camera original it was
exported from (`--originals`); a photo with no matching original is still recorded,
without a time, and the command says so.

Home: `$GMS_USED_MEDIA_DB`, else `~/.local/share/gomoveshift/used-media.sqlite`.

## Who writes and reads it

- `gomoveshift journal-day` reads it by default (`--used-ledger PATH` to choose the
  file, `--no-used-ledger` to skip it). A photo already used is never a candidate;
  `review.html` shows it as "already used: <use>" and `run.json` carries `used_in`.
  The picks are recorded as `journal:<trip>/day-N` only after a successful `--apply`
  save, so a dry run records nothing; that save replaces the day's earlier rows.
  Rebuilding the same day ignores its own earlier rows, so a rerun picks the same
  photos again.
- The Meta photo posts and the Instagram carousel are made from the picks folder,
  so recording the picks covers them.
- `gomoveshift used-media add <folder> --use <use> [--originals <camera folder>]`
  records a folder that went out another way (a backfill of past "Day N post picks"
  folders, a recap set). Give `--originals` whenever the folder holds exported
  copies, so the second-shot rule works for them.
- `gomoveshift used-media check <folder>` prints `used`/`unused` for each photo, for
  picking a recap from unused shots.
- `gomoveshift used-media forget --use <use>` drops a use that never went out.
- `gomoveshift used-media list` prints every row.

Not covered yet: video clips in reels (they are not photos and have no pHash here).

## Verification

`tests/test_journal_day.py`: a downscaled no-EXIF copy matches its original and an
unrelated photo does not; a reframed second shot (8 bits off) taken 20 s later
counts as used, but not 10 minutes later or with no time; a backfill with
`--originals` takes each copy's time from its original; a version 1 ledger is
upgraded in place; a newer schema is refused; a used photo is left out of a
day and the day's picks are recorded; a rebuild keeps its own picks; the CLI add,
check and forget round trip; the parser takes the new flags.
