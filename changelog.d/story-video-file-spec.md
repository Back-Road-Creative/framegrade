### Fixed

- A reel's Facebook and Instagram stories no longer post the reel file as it is when it breaks
  Meta's story file spec. A reel over 95 MB, or not 8-bit 4:2:0 H.264/HEVC, now gets a story
  version at full speed (H.264 yuv420p, bitrate capped so it fits). Instagram stories take 100 MB
  at most, against 300 MB for reels. The Baltimore reel (37 s, 103.5 MB 10-bit HEVC) posted as a
  reel but failed as a story with ProcessingFailedError.
