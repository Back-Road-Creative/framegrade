### Changed

- A photo reel's place line is checked against its stills' GPS from the plan (a town within 0.5 km of any still, else the county of the first fix), and the outcome line says how many fixes were Google Photos map pins.
- journal-day hands a photo reel given no `--reel-place` the day's county as its place line, the journey's base county when the notes name no place and no photo has GPS.
