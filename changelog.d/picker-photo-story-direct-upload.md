### Added

- A photo post with no public photo address (a media-bridge Picker photo) now gets its Facebook Page story: the story client uploads the approved photo's own bytes as a multipart `source` to `/{page}/photos` with `published=false`, then posts `/{page}/photo_stories` with that photo's id. The bytes must still match the approved sha256, be a JPEG and be at most 10 MB, or the story is refused with one alert and nothing sent. `photo_story_step(image_file=...)` names the photo's file; the photo story ledger (`meta_story_photos`) keeps the file and sha256 (two new columns, added to an existing ledger), so the recurring story pass can ask again. A photo with a public address keeps the `url` upload. An Instagram photo story still needs the public address.

### Changed

- A Facebook photo story's byte upload that failed or answered with no photo id is not asked again in the same pass; the next story pass reads the surface before it asks (one alert, as before). An unpublished upload answered without a photo id is now "not sent" rather than a lost story answer.
