### Added

- `day-reels render-clip --quote-shot LABEL --shots shots.json` times the quote inside a named shot
  the way the queue-time reel does; the receipt and output record the quote window.
- `day-reels render-clip --quote-source URL` verifies the quote word for word on that page before
  anything renders and records the verification in the receipt; a quote with no source, or one the
  page does not carry, is refused.

### Fixed

- `day-reels render-clip` checks the title card on the same one-or-two-line layout the real burn
  uses, so a title such as "Assaranca Waterfall and Granny's Pass" is no longer refused as too long.
