### Added

- `gomoveshift queue cancel --id N --reason TEXT [--apply|--yes]`: the audited way to cancel one delivery row (dry run by default; refuses published, failed, already-cancelled or live-leased rows; records an `operator_cancel` audit row).

### Fixed

- The story step and the drive-cadence sidecar lookup now find a publish plan whose recorded path went stale (the run's output moved) under the queue dir or the output dir, instead of failing every pass.
- A published post whose publish plan is unreadable everywhere is reported once as a story alert instead of printing the same skip on every hourly pass.
