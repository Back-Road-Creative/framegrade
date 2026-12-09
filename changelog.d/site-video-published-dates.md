### Added

- `sync-site --journeys` now stamps YouTube's own `snippet.publishedAt` as `published` on every site video entry (`days[].videos[]` on journey pages incl. the archive, and `scenic_drive` on scenic-drive pages) that lacks one, for public videos only, so the site's `VideoObject` carries `uploadDate`. An existing `published` is never overwritten, non-public or unknown ids are counted and left alone, and the edit is one inserted line per entry, leaving the rest of each page byte-identical.
