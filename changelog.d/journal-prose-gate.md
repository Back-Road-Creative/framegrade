### Changed

- The journal-day draft now defaults to the `sonnet` model on the `claude-cli` backend (it was `haiku`, which kept returning near-verbatim dictation). The rules ask for past-tense, written-desk prose and a `social_text` that covers the whole day in order.

### Added

- A journal-day draft that still reads as dictation (a long run copied from the notes, "I'm out here", "now I'm headed", "I got a picture of it", filler) is sent back once with the sentences named. If it comes back the same it is kept, with a warning on the review page listing the sentences.

- Journal photo descriptions are now short labels (at most 6 words, no commas): the place a photo was taken, or one plain subject. A description that lists what the photo shows is replaced with the photo's place label, with a warning.
- A question the notes ask ("we'll have to figure out what that is") is answered in the entry from the facts, never left as "nobody knew".
- A photo the voice notes say he took ("I got a picture of it") is always placed in the post; a small, distant figure no longer counts as a face.
- Every journal photo has its licence plates blurred (plates only, the video pipeline's plate model) before it is posted or used in a reel; no plate model means no photo.
