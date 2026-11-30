### Fixed

- The Windows release build no longer refuses `gomoveshift/tracking/data/facebook_caption_edits.json`, the public reel id list the app reads, which had failed every release since at least v0.3.157. A test now audits the real shipped tree, and any other file in a private-looking folder is still refused.
