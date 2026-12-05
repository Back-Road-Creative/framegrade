### Added

- A reel the media bridge delivers (`FacebookReelDelivery`) now reaches its
  story too: its new `story=` step (`meta_surfaces.reel_story_step`) runs once,
  when the reel is first confirmed published, and records it
  (`meta_story_reels`) for the recurring story pass (`meta_surfaces.reel_contents`).
  The brand's `surfaces: reel:` decide as for a day reel: Facebook's story is
  Meta's own card, checked, and posted from the reel's own file only when none
  came; posted once, never twice, one alert on failure.
- A video story is posted only from a file that is there and, when the approved
  reel's sha256 is known, still matches it; otherwise it is refused before any
  request, with one alert.
