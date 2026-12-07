### Fixed

- Drive Short text now clears every platform's interface and has a dark backing box. Shorts are
  posted again as Facebook, Instagram and YouTube reels, but their place line, YouTube line and
  `gomoveshift.com` were burned with no box. A long place line wrapped at a fixed 40 px margin and
  ran under the right-hand button column. Each line now sits on a box, the place line wraps inside
  the safe zone, and every Short's text is checked against the safe zone before ffmpeg runs; a Short
  that fails the check is refused and not encoded. Shorts burned before this change re-render on
  resume.
