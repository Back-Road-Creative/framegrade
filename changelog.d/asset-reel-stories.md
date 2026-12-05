### Fixed

- Reels queued with `queue enqueue-asset` (`asset:<sha8>` projects) now get their Instagram story and Facebook story check from the recurring story pass, and `queue share-story` finds them, as for day reels. A reel whose publish plan cannot be read is reported and skipped; it no longer stops the pass for the other reels.
