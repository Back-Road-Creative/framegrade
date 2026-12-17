### Added

- `journal-day --keep-all-photos`: the website day keeps every edited photo of the
  day (at most 10, the best-scoring 10 in capture order past that; the rest are
  `over-the-limit` in `picks.json`). No look-alike or unplaced-photo drop: a photo no
  paragraph takes goes after the last paragraph with no `[photo N]` line. Photos used
  on another day and photos the model saw a face in are still left out. The
  svc-media-bridge worker passes it when it builds a day from the Drive photos folder.
