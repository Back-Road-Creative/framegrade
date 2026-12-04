### Changed

- `photos reel`: each photo now gets a move chosen from what is in it (a drift that lands on the subject, a push toward it, a rise from foreground to horizon, or a closing pull-back), never the same move twice running, with durations set by the move and half-second dissolves between photos. Frames are resampled at sub-pixel precision, so slow moves glide. `--focus N=X,Y` sets a photo's subject by hand. The default base length per photo is 3.5 s.

### Added

- `photos reel` refuses a soft or undersized photo, naming it (`--allow-low-quality` renders it anyway), and prints the move, length, subject and sharpness it chose for each photo.
