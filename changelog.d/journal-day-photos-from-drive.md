### Added

- `journal-day --photos-drive-folder ID --photos-date YYYY-MM-DD` copies the day's phone photos from a Drive folder (read-only, 3 levels down, with the day-reels sign-in) into an empty photos folder before the run: full size, EXIF kept, the phone's own `YYYYMMDD_HHMMSS` names, the newest `~N` edit of each capture time. `RcloneDrive.list_tree` lists a folder tree read-only.
- A photo with no EXIF capture time is timed by its phone name (`YYYYMMDD_HHMMSS`, `time_source: "file name"`), so the GPX track places it.

### Changed

- `--gpx-drive-folder` reads the folder 3 levels down (copied by Drive id; of two files with one name the first by path is kept), so the trip folder that holds the day's photos can hold its tracks too.
