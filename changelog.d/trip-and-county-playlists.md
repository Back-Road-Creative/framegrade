### Added

- Trip and county YouTube playlists (`pipeline/playlist_registry.py`): one playlist per journey, titled from its dates (`"Ireland Road Trip – Nov–Dec 2026"`), and one per Irish county once it has `playlist_reconciler.county_min_long_forms` public long-forms. Filed at upload and by the nightly `reconcile-playlists --apply`; `reconcile-playlists --registry` is the dry run (per-video CSV report). Off until `playlist_reconciler.registry_enabled` is true. Every upload path refuses a video whose recording date falls in two trips, or in a trip in another country, before the insert.

### Fixed

- Instagram captions and first comments carry at most five hashtags (`text_format.INSTAGRAM_MAX_HASHTAGS`), Instagram's limit since December 2025: shorts, day reels, journal day posts and photo posts.
