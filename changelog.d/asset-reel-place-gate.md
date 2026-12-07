### Fixed

- `queue enqueue-asset` now refuses a reel that does not carry a measured county place line and
  the site text, before anything is written or queued. A drive Short must have a GPS-voted
  county in its drive record and a `clip_gps` place line in the drive's shorts audit (a placeless,
  bracket or inherited label is refused); a standalone phone reel must have its render receipt
  showing a place; any other vertical file with no record is refused. No county, no reel, and
  the owner-approval flags do not override it.
