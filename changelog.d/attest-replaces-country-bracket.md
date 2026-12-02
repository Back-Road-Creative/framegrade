### Fixed

- `queue attest-bracket-place` refused the very drive it was written for. The Clonakilty
  LF sidecar already held the "Ireland" bracket a `--bracket-gpx` render wrote over the same
  two fixes, and any different valid bracket refused. The person's word now replaces that
  unattested country record when its two fixes match by place and time (the day tracks were
  renamed since). A bracket over other fixes, another country, or any other level still
  refuses, and the old file is kept as `.pre-attest`.
