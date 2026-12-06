### Changed

- The journal-day draft now defaults to the `sonnet` model on the `claude-cli` backend (it was `haiku`, which kept returning near-verbatim dictation). The rules ask for past-tense, written-desk prose and a `social_text` that covers the whole day in order.

### Added

- A journal-day draft that still reads as dictation (a long run copied from the notes, "I'm out here", "now I'm headed", "I got a picture of it", filler) is sent back once with the sentences named. If it comes back the same it is kept, with a warning on the review page listing the sentences.
