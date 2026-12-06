### Changed

- The journal day's route reel (trail film) now hides the stay without an address: it always trims 500 m off both ends of the track, so the map never shows where the day started or ended. `photos.route_reel_privacy_zones` is now optional and only adds interior zones (owner, 2026-12-06: no hand flags).
- `--every-photo` also keeps photos shot before the recording (or in its trimmed-off start) as "Before the trail" bookends instead of leaving them out.
- `photos.route_reel_profile` / `--route-reel-profile` may name a folder of launch profiles; the day takes the smallest one whose local raster covers its track, and none covering it refuses the reel, named.

### Added

- `photos.gazetteer`: the default GeoNames country file for the journal day (the production intake passes no `--gazetteer`), so the route reel's place names work unattended. With no gazetteer the route reel is refused, named.
