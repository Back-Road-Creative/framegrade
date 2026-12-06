## Route Story film: every photo, place captions, enhanced stills (`film.py`, `hud.py`, `still_selection.py`)

Three `film.py` options the journal day's route reel (`gomoveshift/journal_day/route_reel.py`) always
passes, so the trail film shows the whole day with place names and the enhanced photos.

- `--every-photo` keeps every placed photo: it implies `--no-best-pick`, skips the stills cap
  trim below and the preset's `max_photos`, and never shrinks `--photo-seconds`. The map is what
  gives way: with `--target-seconds` it gets what is left (`still_selection.every_photo_map_seconds`);
  without one, a plan over the preset's ceiling shrinks the map to fit it. Below
  `EVERY_PHOTO_MIN_MAP_SECONDS` (8 s) of map the run is refused before any render, naming the
  photos, clips and scenes that fill the length. It also turns on `--pre-trip-photos`: a photo
  shot before the (trimmed) recording plays as a "Before the trail" bookend, never left out.
  The journal day's route reel always runs this way.
- `--photo-captions-json FILE` (an object of photo file name -> caption) draws each placed still's
  place name on it. Every placed photo the film shows must have one, else the run is refused before
  any render.
- `--still-source pregraded` with `--pixels-dir DIR`: each photo's still is its already-graded file
  `DIR/<photo name>.<ext>` (a journal day's enhanced file), read as is (`hud._load_pregraded_still`),
  never graded again; the original in `--photos-dir` still gives the EXIF capture time. Every photo
  must have exactly one such file, checked before any render. The folder reaches the spawned
  still-loading workers through `hud.PIXELS_DIR_ENV`.

The journal day writes the captions and the map labels from an offline GeoNames gazetteer
(`gomoveshift/journal_day/route_labels.py`, `--gazetteer`): nearby peaks, beaches, headlands,
islands, bays and villages within 8 km of the track, and each stop as "X, County Y",
"Near X, County Y" or the county. A photo with no place name refuses the reel. The gazetteer is
`--gazetteer` or `photos.gazetteer` in the config; with neither the route reel is refused.

The route reel always trims 500 m off both ends of the track (`route_reel.STAY_TRIM_M`, passed
as `--trim-start-m`/`--trim-end-m`), so the map never shows where the day started or ended
(the stay); `photos.route_reel_privacy_zones` only adds interior zones. Photos shot in the
trimmed ends play as bookends. `photos.route_reel_profile` may be one launch profile or a folder
of them: the day takes the smallest profile whose `local-bounds` covers its track
(`route_reel.pick_profile`), and none covering it refuses the reel, named.
