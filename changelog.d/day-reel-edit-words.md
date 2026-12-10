### Added

- `day-reels pending --json` shows every word a day reel posts (Facebook description, Instagram caption,
  YouTube title, description and tags, and the three first comments) with a `words_digest`, and
  `day-reels edit-words` writes the owner's version into the publish plan and the unposted first comments,
  so what he edits is exactly what posts. It refuses once the reel is approved, started or leased, when
  the render or words are not the ones he saw, or when a platform limit is broken, or when the poster's final-text review would refuse the YouTube words. A re-render of an
  edited reel is refused instead of replacing the edit; a run again with the same inputs keeps it.

### Changed

- A day reel's Instagram first comment is now `<date> in full: link in our bio.` (links in Instagram
  comments do not open, so it points at the bio link; no link, no hashtag). Before, Instagram got none.
