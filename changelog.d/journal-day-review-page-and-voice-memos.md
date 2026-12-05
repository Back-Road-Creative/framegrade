### Fixed

- `journal-day` printed a `review.html` path it had not written when the run
  stopped early (no readable photos). The stopped run now writes the page,
  headed `Blocked` with the reason; the path is printed only when the page
  exists, and an earlier run's page is removed first.

### Added

- `journal-day --voice-notes` also takes the phone's own voice memos: a folder
  of audio files (`.m4a`, `.mp3`, `.wav`, `.ogg`, `.3gp`, `.aac`) or one file.
  Each is timed by its `creation_time` (ffprobe), else a `YYYYMMDD_HHMMSS` file
  name in `--time-zone`, and placed by the day's GPX track at that time; one
  with no time or no track places nothing and is named in a warning.
