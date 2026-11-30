### Fixed

- A run that uploads nothing to YouTube (for example an audit-only re-measure with `--skip-upload --no-youtube-upload`) is no longer stopped in Phase B/C or Phase D because its long-form title exactly matches the same drive's own live video. No duplicate can reach the channel, so the title is kept. A run that does upload, an unknown owner, or another drive's video is handled as before.
