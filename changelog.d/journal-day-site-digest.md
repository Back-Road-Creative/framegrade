### Added

- `journal-day --apply --site-digest SHA256`: a day that changed on the site since the
  caller read it (a hand edit made while the model wrote) is refused before any upload,
  so a cleanup never writes over it.
