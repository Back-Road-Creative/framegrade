### Fixed

- Day reels and standalone phone reels no longer burn text over the clip's subject. The title
  card and the place line sat at fixed heights (26 % down, and just above the caption band), so
  the sheep reel had both over the sheep. The burn now boxes every person and animal the COCO
  detector finds (5 frames a second, with one sample either side of each line's seconds) and
  places each line where it misses them for the seconds it is shown and stays inside the
  platforms' safe zone, moving, aligning or wrapping it at its readable size as needed. Text that
  still touches the subject refuses the render, so it is never posted, and the receipt records the
  subject boxes and each line's box.

- Burned reel text may use what the platforms' interfaces leave free on an organic reel, not
  their ad margins: the safe zone grows from 15-65 % of the height and 6-82.2 % of the width to
  13-77.1 % and 6-94 %, with the right-hand button column kept clear only where it is (its steps
  from 26 % down) instead of as a full-height strip. Each platform's own numbers are in
  `reel_safe_zone.PLATFORM_UI`; a reel posted to all three keeps clear of the union.

### Added

- `python -m gomoveshift.publishing.day_reel_text_check CLIP [--title] [--country] [--place]
  [--quote] [--png]` prints a real clip's subject boxes, where each line would go and whether the
  gate passes, without rendering.
