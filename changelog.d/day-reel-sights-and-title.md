### Added

- Coming-up line (owner, 2026-12-06): a day reel request's `coming_up` (the day's sights; `journal-day --reel-coming-up`) is burned as `Coming up: <sights>` under the Day N card for its 3 s, inside the card's box so it is placed off the subject and inside the safe zone with it, never shrunk under the readable floor. It leads the YouTube title (`Day N: <sights>, <place>`) and the Facebook, Instagram and YouTube texts. One that names another county is refused before any render (`publishing/reel_sights.py`).

### Changed

- A day reel's YouTube title is never only a place name (owner, 2026-12-06): it opens with `Day N`, then the coming-up sights or the sights the title card names, else the caption's first line or first sentence after the place line (`day_reels.day_reel_title`); a title that would still be only a place falls back to `Day N, <place>, GoMoveShift`.
