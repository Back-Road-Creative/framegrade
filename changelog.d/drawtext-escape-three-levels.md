### Fixed

- Burned text with an apostrophe, a backslash or a `%` now shows exactly as written. The
  drawtext escaper escaped one level where FFmpeg reads the text three times, so a day
  reel quote like "There's hope with the sea." broke the filter and burned the filter's
  own options across the top of the frame, and `100%` or `A\B` burned wrongly. This
  covers day reel title cards and quotes, Shorts location text and long-form on-screen
  text, which share the one escaper.
