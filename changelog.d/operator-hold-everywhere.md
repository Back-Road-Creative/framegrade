### Fixed

- An operator hold now stops every publish path, not only `health heal` and `health backlog`: the social queue drain (every platform), every YouTube insert, Phase D's long-form upload, the website push and day reels all ask one check (`gomoveshift/operator_hold.py`). `no-auto-resume` beside a drive's recipe holds that drive; `publish-hold` in the GMS config home holds everything. A guard test fails when a new publish path skips it.
- `health check` raises a hung job at once: a job jobwatch marks `stalled` is a `job_stalled` incident, pushed the tick it is seen (it was shown only on the digest and board).
- `health check` raises an operator hold left on for over 12 hours (`operator_hold_stale`); a held drive was a note only.
- Rule 14 (`install_deferred`) also reads the `.venv` the services actually run (launches still use the published `.venvs/current`), and alarms 30 minutes after the pin landed instead of 6 hours after a check first saw it.
