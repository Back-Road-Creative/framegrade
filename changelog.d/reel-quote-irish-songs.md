### Added

- Day reel quotes now come from Irish musicians and songwriters as well as poets and authors (owner, 2026-12-06). `publishing/reel_quote.py` ranks candidates by fit to what the clip shows, then the owner's order: Dave King's (Flogging Molly) and Christy Moore's own songs, the original Irish songwriters of songs they perform, other Irish songwriters, then poets and authors; a public-domain or traditional line beats a copyrighted one, and plainer words break ties. `python -m gomoveshift.publishing.reel_quote pick` verifies the winner word for word on its cited page and writes the record `journal-day --reel-quote-source` takes; `... brief` prints what the AI is asked to suggest. The curated pool holds public-domain lines only.

### Changed

- A day-reel request's `quote` needs its `quote_source` record or it is refused: kind (song lyric, poem, prose), tier, rights, attribution, cited source page with its verification, and fit to the clip. A copyrighted line is at most 12 words. The reel shows the attribution (artist or author, work, year where known) after the words. `journal-day --reel-quote` without `--reel-quote-source` stops the run.
