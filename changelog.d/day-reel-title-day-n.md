### Changed

- A day reel's YouTube title is never only a place name (owner, 2026-12-06): it opens with `Day N`, then the sights the title card names, else the caption's first line or first sentence after the place line (`day_reels.day_reel_title`); a title that would still be only a place falls back to `Day N, <place>, GoMoveShift`.

### Added

- Quote place gate (owner, 2026-12-06): a day reel's quote that names a place other than the reel's own place line, county or country (any Irish county, or a name in `photos.gazetteer`) is refused before any render (`publishing/quote_places.py`, run in `day-reels`' pre-render gate and in `journal-day` before any model call and at the hand-over). A quote with capitalised words and no gazetteer set is refused, since it cannot be checked.
