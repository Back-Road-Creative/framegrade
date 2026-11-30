### Changed

- No route can queue a reel to fewer than Facebook, Instagram and YouTube: building any reel's bundle (day-reels, `enqueue-asset`) refuses a vertical or square video of 180 s or less whose platforms leave one out, and a day reel YouTube would not take as a Short is refused instead of being queued without YouTube.

### Added

- Day reels open with a 3 s title card, `Day N` beside the Irish flag, on by default; a request's `title_card` (or `journal-day --reel-title`) changes the words, `false` turns it off.
- `journal-day --apply --reel-video <file>` hands a reel made on this machine to day-reels through a local inbox, so it posts to Facebook, Instagram and YouTube with the day link as the first comment, with no hand scheduling.
- `journal-secret` stores the journal API signing key once in SOPS (from the terminal or `--from-file`, which deletes the file after); `journal-day --apply` reads it from there when `GMS_JOURNAL_SECRET` is unset.
- The used-photo ledger remembers each handed-over reel's frames, and a reel made mostly of clips already posted is refused.
