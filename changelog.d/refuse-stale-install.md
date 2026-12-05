### Fixed

- Renders (`drive`, `pipeline`, `process`, `batch`, `day-reels`, `journal-day`,
  `route-story-film`) and posts (`dispatch-queue`, `publish-journal`, `upload`)
  refuse with exit 75 when the installed release is older than the newest
  release tag and a newer release has been out for over 2 hours. An unknown
  newest release refuses a render and lets a post go ahead. `health check`
  raises a `release_behind` incident for the same gap.
