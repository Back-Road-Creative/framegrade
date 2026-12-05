### Fixed

- Every published Facebook and Instagram video post now gets its stories from the recurring story pass, and `queue share-story` finds it, whatever the project is called: day reels, `queue enqueue-asset` reels (`asset:<sha8>`) and long-form Shorts (`nctopa-*`, `ireland-*`). The pass selects by delivery state, not project name; photo deliveries stay with the photo ledger. A post whose publish plan cannot be read is reported and skipped; it no longer stops the pass for the others.
