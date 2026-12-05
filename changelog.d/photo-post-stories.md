### Added

- Photo posts get their story too: the Instagram photo and carousel delivery, the Facebook photo delivery and the Facebook photo set delivery take a `story=` step (`meta_surfaces.photo_story_step`). It runs once the feed post is confirmed live, and it posts the story through the same ledger as reels, once, never twice. A story failure never changes the delivery. The post is recorded for the recurring story pass in `dispatch-queue` (its summary line is now `stories:`), which handles photo posts' stories for 24 hours the same way it handles reels: it reads them back, asks again after a failure, and alerts.
- `gomoveshift queue share-story --project P --platform facebook|instagram`: the pipeline shares one live post or reel to its story. It reads the story surface first and never doubles a story. Dry run unless `--apply`, and it honours the operator's publish hold.

### Changed

- A story the pipeline posted is read back on the surface. One that is not there 30 minutes later is one `META STORY FAILED` alert.
- A story request that made nothing is asked once more right away. If it fails again, or is refused for good (for example, a Facebook video story over 60 s), that is one `META STORY FAILED` alert. One that may pass is asked again on the next story pass.
- A story step that raises is asked again on the next story pass, and a second failure in a row is one `META STORY FAILED` alert. One alert each also goes out for an Instagram story container that never finishes, and for a lost request answer whose story never reads back. Neither is sent again.
