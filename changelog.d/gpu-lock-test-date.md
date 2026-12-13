### Fixed

- A GPU-lock test hard-coded a waiting render posting at 2 PM on 2026-12-13 to stand for "later than today", so it failed every CI run after that moment. The render now posts three days from the test's own clock.
