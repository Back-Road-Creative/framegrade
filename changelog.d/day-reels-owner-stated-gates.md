### Added

- A day-reel request can carry `photo_post_at`, the owner's word (ISO-8601 with a UTC offset, kept as UTC) on when the day's photo post went live, for a photo post published from a browser that never reaches the media bridge's spool. It is used only while the spool can be read and has no published row for the day (a spool row always wins), and the outcome line says the time was owner-stated. A time with no offset, one that is not a time, or one after now holds the reel saying why. Until now such a reel was held for ever (`day_reel_held_for_photo_post`).
- `journal-day --reel-place`, `--reel-at` and `--reel-photo-post-at` write the request's `place`, `at` and `photo_post_at` (with `--reel-video` or `--reel-video-id`); `day_reels.drop_local_request` takes the same three.

### Changed

- A day reel whose clip has no GPS fix (a `photos reel` render) now shows a requested place when the geocoder has it as a county or a broader area inside a country (state, province, region), said on the outcome line. A town, townland, bare country, or a name the geocoder can't place still needs a fix and shows nothing.
- Every request to the GoMoveShift site goes through `gomoveshift/site_http.py`, which names the agent the site accepts (it answers HTTP 403 to Python's default agents): day reels, `journal-day`'s journal API and trip list, and the photo URL checks. A test fails when product code opens a URL with urllib anywhere else, outside a short allowlist of modules that never touch the site.
