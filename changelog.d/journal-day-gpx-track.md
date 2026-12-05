### Added

- `journal-day` places photos from a GPSLogger GPX track first (`--gpx-dir`, or
  the Drive folder with `--gpx-drive-folder`), then a flagged voice-note time
  (`--voice-notes`), then Google Photos GPS, then the day's county. Time zones
  come from `OffsetTimeOriginal`, else `--time-zone` or the trip's zone.
  `--reel-only` places its stills the same way.
- `journal-day` finds walks in the track and tells each in one fixed sentence
  (`walks.json`), with the photos taken during it; the sentences are the post
  text's last paragraph.
- `journal-day --route-reel`: an opt-in 9:16 Route Story map reel of the day,
  with the stay location hidden, handed to day-reels on `--apply`.

### Changed

- `journal-day` no longer places photos under the places the notes name in
  time order; notes name places, never where a photo is.
