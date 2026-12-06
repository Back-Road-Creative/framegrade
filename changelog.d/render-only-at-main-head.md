### Fixed

- A render no longer starts on a Framegrade install that lacks merges already on `main`
  (2026-12-06: #887 and #888 merged after v0.3.238 and renders kept running v0.3.238).
  Every render path (long forms, photo reels and stills, day reels, journal days, Route
  Story films, and the `python -m` render modules) refuses with exit 75 until the
  installed commit is `main`'s head, read in the same cached `git ls-remote` as the
  release tags; an unknown head or install commit refuses too. One phone alert per stuck
  install. Every CLI command and `__main__` module must be classified in
  `release_guard`, or the tests fail.
