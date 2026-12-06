### Added

- A drive's title is checked before Phase A: a `--per-lf-location` / `--placeless-label` label or a checkpointed bracket route that is only a country ("Ireland"), or that duplicates a live channel title, stops the run as a `title` pre-flight blocker (naming the clashing video) instead of after the scoring pass. A stale country-level bracket record earns no label.

### Fixed

- `gomoveshift enqueue-asset --apply` no longer prints `enqueued=0 already_present=0` and exits 0 when the plan was refused (for example `duplicate_content:youtube title matches delivery 427`). It prints each refusal reason and exits 3 when nothing was enqueued because of a refusal.
