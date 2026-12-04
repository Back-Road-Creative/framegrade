### Added

- `dispatch-queue --apply` now runs each published day reel through `meta_surfaces` after the first comments: the Instagram story is posted once (`publishing/meta_story_clients.py`, the Graph story clients), and Facebook's own reel story card is checked to appear exactly once. The operator hold stops it; a failure is said in the drain output and never fails the drain. A `META AUTO-SHARE` or `META STORY CHECK` line is also a phone push.
