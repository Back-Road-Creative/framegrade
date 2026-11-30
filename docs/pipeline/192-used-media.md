## Used-media ledger

A journal day picks from that day's own folder, so nothing stopped a recap, a
highlight post or a later day from reusing a photo that had already gone out.
`gomoveshift/journal_day/used_media.py` remembers every used photo.

## What it stores

One sqlite row per (photo, use): the photo's 64-bit DCT pHash (the same hash as
`journal_day/photos.py`), where it went (`use`, for example
`journal:ireland-2026-11/day-12` or `recap:ireland-2026-11/southwest`), the source
path and the time. `PRAGMA user_version = 1`; a newer file is refused. A photo
within 5 bits of a recorded one counts as used, the same rule as a day's own
look-alikes, so the 2048 px no-EXIF copy in a "Day N post picks" folder matches the
camera original it came from.

Home: `$GMS_USED_MEDIA_DB`, else `~/.local/share/gomoveshift/used-media.sqlite`.

## Who writes and reads it

- `gomoveshift journal-day` reads it by default (`--used-ledger PATH` to choose the
  file, `--no-used-ledger` to skip it). A photo already used is never a candidate;
  `review.html` shows it as "already used: <use>" and `run.json` carries `used_in`.
  The exported picks are recorded as `journal:<trip>/day-N`. Rebuilding the same day
  ignores its own earlier rows, so a rerun picks the same photos again.
- The Meta photo posts and the Instagram carousel are made from the picks folder,
  so recording the picks covers them.
- `gomoveshift used-media add <folder> --use <use>` records a folder that went out
  another way (a backfill of past "Day N post picks" folders, a recap set).
- `gomoveshift used-media check <folder>` prints `used`/`unused` for each photo, for
  picking a recap from unused shots.
- `gomoveshift used-media forget --use <use>` drops a use that never went out.
- `gomoveshift used-media list` prints every row.

Not covered yet: video clips in reels (they are not photos and have no pHash here).

## Verification

`tests/test_journal_day.py`: a downscaled no-EXIF copy matches its original and an
unrelated photo does not; a newer schema is refused; a used photo is left out of a
day and the day's picks are recorded; a rebuild keeps its own picks; the CLI add,
check and forget round trip; the parser takes the new flags.
