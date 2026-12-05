### Fixed

- A day reel made from a phone clip with no GPS tag no longer burns no county line.
  Its place now comes from the clip's GPS, else the day's GPX track (`photos.gpx_dir`)
  at the clip's recording time (a point within 120 s), else the reel is refused before
  any render, with the reason. The outcome line and receipt say how the place was found
  (`GPX 0s from <time>`). The county is never typed in or taken from the trip's region.
- Every day reel passes one pre-render gate: a reel with no flag, title card, place line
  or site text is refused before the privacy pass and the encode, naming each missing
  item. Text on the subject or inside the platforms' interface was already refused by
  the burn; the real renderer now always runs it with the complete-text check on.
