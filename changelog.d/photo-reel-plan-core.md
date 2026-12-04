### Added

- `photos.reel_plan` writes a photo reel's plan (`reel-plan.json`: the developed stills it keeps, by sha256, their order, focus, the move chosen per photo from its content, seconds and quote) and renders a reel from that plan alone, frame for frame what `photos reel` makes from the originals, so the originals can go once it is planned.
- A plan whose stills are missing or changed, or that breaks its schema, is refused naming the still, never planned again.
