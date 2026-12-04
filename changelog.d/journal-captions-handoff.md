### Added

- `journal-day --apply` now hands the saved day's reviewed captions (the Facebook caption and first comment, the Instagram caption) to the media bridge: one file per day under `$GMS_DATA_HOME/journal_captions/inbox/` (`<trip>-day<N>.json`, written atomically; a later save of the same day replaces it). `gomoveshift journal-captions pending --json` prints them (schema `gms.journal_captions_pending/v1`), read-only, for the bridge to put those exact words on the day's posts before the one Approve. Until now the posts carried words built from the website entry instead.
