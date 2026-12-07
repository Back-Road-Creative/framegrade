### Added

- `journal-day --retitle "New heading"` changes only the heading of a run kept in `--out` (`post.txt` first line, `run.json` `draft.heading`, `review.json`) with no model call; with `--apply` it saves the kept draft.

### Fixed

- `journal-day --reel-quote` without `--reel-quote-source` (and `--reel-stills` with `--reel-video`) is refused first thing, before the notes are read, the model runs or the day is saved on the site.
