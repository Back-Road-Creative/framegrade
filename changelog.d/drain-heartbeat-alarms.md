### Added

- Each `dispatch-queue --apply` pass writes `dispatch_heartbeat.json` next to the queue (`gms.dispatch_heartbeat/v1`: start, end, exit code, version), and `gomoveshift queue heartbeat [--json]` shows it with its age (exit 1 when stale). Other watchers, such as the workspaces side, read the same file.
- `health check` rule 23 raises `dispatch_stalled` when the heartbeat is older than 90 minutes, or was never written, while a post is due within six hours: a stopped drain cron is now seen before the slot it would miss.
- A due delivery still failing after three passes raises a `delivery_retry_stuck` incident, resolved once it posts.

### Fixed

- The first hourly drain pass after a slot (cron at `:05`) no longer reports the reel it posts as a missed slot; a pass after the slot that did not take it, or a first pass hours late, still does.
- `health check` rule 17 no longer raises `queued_short_stages_gone` for a queued YouTube row the final-text review passes, such as every day reel, which `dispatch-queue` never re-measures.
