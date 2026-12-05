### Fixed

- `journal-day` printed a `review.html` path it had not written when the run
  stopped early (no readable photos). The stopped run now writes the page,
  headed `Blocked` with the reason; the path is printed only when the page
  exists, and an earlier run's page is removed first.

### Added

- `journal-day --notes` takes Samsung Voice Recorder transcripts (UTF-16 or
  UTF-8 `Voice YYMMDD_HHMMSS....txt`), one or a folder, and can be given more
  than once: the day's notes are the plain notes, then the transcripts in time
  order, each headed by its local time, words as the phone wrote them.
- `journal-day --voice-notes` takes the same transcripts (each segment at the
  file name's time plus its offset) and the phone's audio memos (`creation_time`
  from ffprobe, else a `YYYYMMDD_HHMMSS` name), one or a folder, placed by the
  day's GPX track at that time; one with no time or no track places nothing and
  is named in a warning.
