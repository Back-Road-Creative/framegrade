### Added

- journal-day places every photo with no GPS at all (capture-time order under the places the notes name, plus the county), and refines that only with real GPS: the originals' own EXIF first, else a `gps-sidecar.json` of Google Photos map pins; (0, 0) and fixes outside `--gps-bounds` are missing. Each photo's GPS and its source go in `gps.json`.
- journal-day says before the Approve, on the review page and the phone's `review.json`, "no GPS for N photo(s): time order and county used" and "not the original" for a copy with no EXIF GPS and no camera make or model.
- journal-day records every photo by sha256 in `picks.json`, picked or not, with the rule behind it, so the originals can be deleted after the run.
