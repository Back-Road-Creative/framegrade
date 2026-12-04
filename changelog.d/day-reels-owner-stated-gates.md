### Added

- A day-reel request can carry `photo_post_at`, the owner's word (ISO-8601 with a UTC offset, kept as UTC) on when the day's photo post went live, for a photo post published from a browser that never reaches the media bridge's spool. It is used only while the spool can be read and has no published row for the day (a spool row always wins), and the outcome line says the time was owner-stated. A time with no offset, one that is not a time, or one after now holds the reel saying why. Until now such a reel was held for ever (`day_reel_held_for_photo_post`). A reel approved after its slot is moved on the same basis: what each queued reel was booked on is recorded (`day_reel_slot_basis`), and when the spool shows no photo post the late move uses the request's `photo_post_at` (said as owner-stated) or, without one, the booking's own spool time, never before the original slot; an unreadable spool, a bad or future stated time, or a reel with no recorded booking still holds.
- `journal-day --reel-place`, `--reel-at` and `--reel-photo-post-at` write the request's `place`, `at` and `photo_post_at` (with `--reel-video` or `--reel-video-id`); `day_reels.drop_local_request` takes the same three.

### Changed

- A day reel whose clip has no GPS fix (a `photos reel` render) now shows a requested place when the geocoder has it as a county or a broader area inside a country (state, province, region), said on the outcome line. A town, townland, bare country, or a name the geocoder can't place still needs a fix and shows nothing.
