### Fixed

- A day reel's flag comes from its country (any country with a two-letter code), drawn from the colour emoji font; no country still means no flag, and a flag that can't be drawn holds the reel with the reason instead of burning a wrong one.
- A brand with no `seo: cadence: timezone:` is refused when shorts slots are seeded or read, instead of silently using New York.
- An Instagram caption over 2200 characters keeps its trailing hashtags and the bio line; only the body is cut.
- Facebook photo and Instagram errors carry Meta's HTTP status and error code (and subcode) in the raised error and the delivery's recorded error.
- The operator hold also stops changes to posts already live: first comments and their stale-comment corrections, Facebook caption edits, YouTube title syncs (`tools/retitle_apply.py`) and library hygiene. A guard test fails when a new live-edit call skips it.
- A website commit kept local by the hold is pushed by the next `publish-journal --auto-push` run once the hold clears, even a run with nothing new to write.
- A hold met inside the YouTube adapter is counted as a hold: the row stays queued, with no attempt or failure charged.

### Changed

- The trusted cleanliness workflow no longer runs when a PR is marked ready or its title or body is edited; only a new or changed head (or a reopen) runs it.
