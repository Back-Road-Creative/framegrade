### Fixed

- The day reel quote is readable on any background: drawn no smaller than 0.05 of the frame's short
  side (a quote that cannot fit is refused, never shrunk), wrapped within 0.68 of the width, on a
  translucent black box whose opacity (0.45 to 0.85) is chosen from the measured brightness of the
  video under the quote so white text reaches a 4.5:1 contrast, with outline and shadow scaled to
  the frame. If the cap cannot reach 4.5:1 the render fails.
- The day reel quote is placed from the footage, not at a fixed height: the render scans the quote's
  window for scene detail (Sobel edges, busiest row of each candidate box, worst frame) over every
  position inside the platform safe zone and takes the quietest, the higher on a tie. It never
  covers the mountains, horizon or surf; if no position is quiet enough the render fails with
  "quote would cover the scene". Contrast and scrim opacity are then measured at the chosen spot.
