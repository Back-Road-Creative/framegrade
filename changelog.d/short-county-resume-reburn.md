### Fixed

- A resume that adds a Short to `--short-county` (or takes one off) now burns that day's Shorts again. Before, a checkpointed Phase B+C never reached the Shorts render, so the resume re-ran only the metadata step and the Short kept its old burned place name (Galley Head Short 6, "Owenahincha"). The Shorts audit sidecar records `county_only` per Short, and the resume marks only the changed day for a re-burn; its long-forms and unchanged Shorts are reused by their burned-text fingerprints.
