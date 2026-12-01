### Fixed

- A YouTube row left `uploaded` (its video id recorded, the playlist step still owed) is now included in the dispatcher's daily published-video recheck. Before, only `published` rows were looked at again, and a resumed `uploaded` row skipped the lookup, so a video removed from YouTube while its row waited stayed `uploaded` and nothing reported it. Now a video missing on two lookups moves the row to `missing_remote` and opens a `youtube_video_missing` incident. It is never re-uploaded. A row whose lease is still live is skipped.
- `publishing-status --validate` now says when each `missing_remote` row was found missing. The time comes from its audit log entry, or from the row's last update when there is no log entry.
