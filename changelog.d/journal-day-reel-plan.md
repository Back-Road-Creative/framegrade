### Added

- `journal-day --reel-stills` plans the photo reel before the Approve and writes `reel-plan.json` (stills by sha256, order, focus, the move chosen per photo, seconds, quote) beside the developed stills it keeps; `day-reels` renders that plan and nothing else.

### Fixed

- A photo reel whose plan is missing, changed, or does not match its stills is refused with a health incident instead of being planned again after the Approve.
