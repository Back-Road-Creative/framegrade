## Route Story: the resolved plan, always shown, and one pathway (`route_story/review_pack.py`)

Before the map renderer starts (after the preset length ceiling check, so before any
preflight frame or render) `main()` prints `route story plan:` and a JSON block, and writes the
same block to `<output stem>-plan.json` beside the film (`review_pack.echo_film_plan`); when a
review pack is written (`--review-pack` or `--preflight-only`) a copy also goes in
`<output>-review-pack/plan.json`. It needs no flag.
It holds only what the run has already resolved: the preset name, `max_photos` and
`max_seconds`; `target_seconds`, `planned_seconds`, map and photo seconds; photos in (mapped and
bookends) and photos out with a reason each (unplaced, taken before the recording, lost
best-of-look-alike, dropped for the still-share cap); every clip with its seconds (or
`left_out`); and the terrain source (bundle, DEM JSON or flat rasters).

There is one trail-video pathway: `journal-day --route-reel`, the drive's trail film and the
`route-story-film` CLI handler. `tests/test_route_story_single_path.py` fails when another module
imports `route_story.film` or a second map-tile or trail-finder renderer appears; a new caller
needs JP's approval, recorded in that test's allow-list.
