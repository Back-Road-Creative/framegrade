### Fixed

- A photo reel waiting in the local inbox was never rendered by the hourly drain: copying its folder also copied the folder's setgid bit, which the drain's sandbox (`RestrictSUIDSGID=yes`) refuses. The folder's files are now copied without permission bits.
