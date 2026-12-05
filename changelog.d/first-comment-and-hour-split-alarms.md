### Added

- `health check` rule 24 raises `first_comment_failing` for a public post whose first comment has failed and is still not posted two hours after the post went public. Before, a comment that kept failing only printed a count in the cron log.
- `health check` rule 25 raises `day_reel_hour_split` before the slot when a queued day reel's YouTube Short has its hour held by another Short already uploaded or published there, so the drain would post it an hour or more after the Facebook and Instagram reels.
