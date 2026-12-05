### Fixed

- The rehearsal's `worker_down` drill no longer depends on the hour it runs at. The rehearsal copy now starts with the drain's recent hourly passes on record, as the live queue has, so a reel released after the outage is judged against a known drain rhythm instead of the default hour.
