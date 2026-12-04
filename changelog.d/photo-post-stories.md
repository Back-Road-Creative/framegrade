### Added

- Photo posts get their story too: the Instagram photo and carousel delivery, the Facebook photo delivery and the Facebook photo set delivery take a `story=` step (`meta_surfaces.photo_story_step`). It runs once the feed post is confirmed live, and it posts the story through the same ledger as reels, once, never twice. A story failure never changes the delivery.
- `gomoveshift queue share-story --project P --platform facebook|instagram`: the pipeline shares one live post or reel to its story. It reads the story surface first and never doubles a story. Dry run unless `--apply`, and it honours the operator's publish hold.

### Changed

- A story the pipeline posted is read back on the surface. One that is not there 30 minutes later is one `META STORY FAILED` alert.
- A story request that made nothing is asked once more right away. If it fails again, or is refused for good (for example, a Facebook video story over 60 s), that is one `META STORY FAILED` alert.
