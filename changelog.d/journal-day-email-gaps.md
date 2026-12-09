### Fixed

- `journal-day --photos-drive-folder` now warns how many of the day's phone videos it left out (the reel from that folder is photos only), and names how many photos the 60-photo and 80 MB limits leave out.
- `journal-day --reel-only --route-reel` is refused with a clear message instead of quietly dropping the route film.
- A day reel with no free brand slot raises a `no_reel_slot` alert instead of being called "photo post time can't be read".
- The `day_not_public` alert is cleared on the next dispatch pass once the day is public, so it is no longer pushed after the Approve.
- `docs/journal-day.md` no longer says no route can queue a reel to fewer than three platforms (`--reel-platform` can); the day-reel rules (R11, R2 and the rest) are written down in `docs/day-reel-rules.md`.
