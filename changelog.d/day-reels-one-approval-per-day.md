### Added

- One Approve per day covers its reel: `day-reels record-approval --from-day-approval --sha256 <shown render> --evidence "day page <slug>-<n>: signed day approve at <time> by <owner> (receipts sha256 <hex>[, <hex>])"` approves every reel of that journal day whose queued render is one the day page showed, with the day's evidence; a render the page did not show is not approved, exits 2 and raises a pushed `rerendered_after_approval` alert. `--json` prints `gms.day_reels_day_approval/v1`.
- A day reel renders and queues before its photo post is live: only its slot waits (`awaiting_photo_post`), booked by each `dispatch-queue` pass from the spool, then Meta, then the owner-stated time. `day-reels pending --json` adds `slot_waits_for_photo_post`.
- The photo post's live time is read from Meta (the Page's own published posts, matched on the journal link) when the spool has no row. A failed read holds the slot with a pushed `photo_post_unknown` alert and never falls back to a guess; a refused token pauses Facebook. Still not live after 24 h: `photo_post_waiting`.
- New alert kinds in `queue alerts` and `day-reels pending`: `day_not_public` (at queue time), `photo_post_unknown`, `photo_post_waiting`, `reslotted_late`, `rerendered_after_approval`. Both feeds add `push` (`configured`, `problem`).
- `gomoveshift doctor` fails `notify_destination` when no alert can reach the phone, and a `dispatch-queue` pass with alerts it could not push says so.

### Changed

- A re-render after the approval is alerted at render time; a pure re-encode (same plan inputs) carries the approval over, recording both shas; any content change needs a new approval.
- A day reel released after its slot plus the missed-slot grace, for any cause, moves to its next valid slot with a `reslotted_late` alert instead of posting late.
- Due day reels drain first in a pass. YouTube's one Short per hour no longer moves a day reel's YouTube row alone; the reel keeps its slot on all three.
- A slot counts as missed from the drain's recorded passes and its measured cadence, not an assumed hourly cron.
- A paused platform's missed slot is alerted, with the pause as its cause.

### Fixed

- One push per cause: a day reel held at its slot is no longer pushed both as a hold and as a missed slot, and the console's missed-slot check no longer pushes the same slot as the drain (it speaks only for a drain that stopped, once per item rather than once per platform row).
- A Meta access token refused while reading the photo post's time now pauses Facebook instead of being swallowed.
