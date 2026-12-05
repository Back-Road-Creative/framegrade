### Added

- journal-day orders a day's photos by EXIF capture time with its UTC offset, falling back to the file's time and then the folder order, and records which was used for each photo.
- A day whose notes name no place and whose photos have no GPS still posts: every photo is labelled with the journey's base county for that day (`trip.base_regions`, a list of `{from_day, to_day, region}` in the journey's own file, falling back to `trip.base_region`), and the preview opens with "Places: county only (no GPS, no places in notes)".

### Changed

- journal-day takes GPS only from Google Photos full-original downloads (`--gps-originals`); coordinates in an email attachment or a Drive or Media Bridge upload are ignored and said so.
