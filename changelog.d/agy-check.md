### Added

- `gomoveshift llm-check <writer> --json` proves, with the free Antigravity commands only, that a run cannot be charged (credits off, no cloud project or model provider, pinned model present) and that quota is left (every 5-hour and weekly bucket at or above `GMS_AGY_QUOTA_FLOOR`, default 10%). It prints one JSON line and exits 76 when not ready.
- `journal-day` runs the same check before any model call when research or draft uses Antigravity, and exits 76 with that line on stderr when it fails, so a caller can wait for `retry_at`.
- The check fails closed on every shape: every quota group must hold buckets, an empty version, reset time or window is not ready, a writer name is normalised (and an unknown one is not ready), and `llm-check` takes only the known providers.
