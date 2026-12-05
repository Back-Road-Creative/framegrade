### Fixed

- `journal-day --route-reel` now refuses to render when a picked photo cannot be placed on the map (no `OffsetTimeOriginal`, or taken outside the track), and names each one. Pass `--allow-photo-skip NAME` (once per photo) to leave a photo out on purpose. Before, such photos were dropped with only a warning.

### Added

- The Route Story film always prints its resolved plan before the render starts (photos in and out with reasons, clips and their seconds, terrain source, preset caps, planned and target seconds) and saves it as `<output>-plan.json` beside the film (and as `plan.json` in the review pack when one is written). It no longer needs `--preflight-frames`, `--preflight-only` or `--receipt`.
- `tests/test_route_story_single_path.py` fails when a module other than the route reel, the drive's trail film and the route-story CLI handler imports the film renderer, or when a second map-tile or trail-finder renderer appears.
