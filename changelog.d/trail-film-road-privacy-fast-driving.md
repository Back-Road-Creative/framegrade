### Changed

- The journal day's trail film no longer trims 500 m off both ends of the track. A walk started away from home, or a GPS switched on late, keeps every metre (owner, 2026-12-06).
- Drives on the track stay on the trail film's map and play fast (about 3 s each, `--fast-driving`); the walk keeps its pace.

### Added

- Road privacy zones: `photos.route_reel_privacy_roads` (`FILE` or `FILE,BUFFER_M`, default 1000 m) hides every point within the buffer of a whole road, side roads and driveways included, from the map, the line and the place names. A photo pinned inside a zone refuses the reel, named.
- `gomoveshift privacy-road`: fetches a road's lines from OpenStreetMap once and writes a local, name-free GeoJSON file for the setting above.
