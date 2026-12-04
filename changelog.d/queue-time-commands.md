### Added

- `gomoveshift queue add <sidecar> [--await-approval] [--apply]` queues an already-written publish plan by hand, through the queue-time check (dry run unless `--apply`); `queue alerts [--json] [--kind K]` lists the live queue alerts (`gms.queue_alerts/v1`); `queue check --dry-run [--json]` runs every queue-time check against every open item in the real queue, read-only (`gms.queue_check/v1`).

### Changed

- `queue recover-terminal`, `queue restore-cancelled` and the dispatch pass's slot refill run the queue-time check on the row they insert, in the same transaction: a hand recovery of an unapproved day reel is refused; the refill records an alert. `tests/test_queue_time_guard.py` fails on any new route that writes a delivery row around the check.
