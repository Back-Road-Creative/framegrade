### Changed

- The journal day's route reel (trail film) shows every photo of the day (owner, 2026-12-05: Day 20's showed 6 of 16). The film's new `--every-photo` keeps every placed photo (no look-alike pick, no stills cap, no preset photo limit) and shrinks the map instead; a day that cannot fit every photo in 90 s is refused before any render, never cut. With no `--route-reel-seconds` the reel is as long as the day needs, up to 90 s.
- The route reel now runs by itself whenever `photos.route_reel_profile` is set and the day has a GPX track (`--no-route-reel` skips it); a refused route reel then blocks only itself and the run exits 4.

### Added

- Route reel place names from the day's GeoNames gazetteer (`journal_day/route_labels.py`, offline): the map names nearby towns, villages, peaks, beaches, headlands, islands, bays, lakes, cliffs and waterfalls, and every photo stop is captioned with where it was taken (`Narin, County Donegal`, `Near Narin, County Donegal`, or the county). A photo with no place name refuses the reel. Film flag `--photo-captions-json`; new label kinds beach, headland, island, bay and gap.
- Route reel stills come from each photo's enhanced file (`--still-source pregraded --pixels-dir`), graded once; a photo with no enhanced file refuses the reel.
