### Fixed

- A long-form upload counts as done only once YouTube shows it private and scheduled for its slot. Phase D reads every long-form upload back (regular LFs and superlong parts) before booking it: a missing or wrong `publishAt` is set and read again, a slot the upload overran moves to the next free one, and a video that is gone, rejected, failed processing or already public stops the run with `LF_SCHEDULE_UNVERIFIED` and is not booked. A pending LF with no slot in the drive schedule is refused before `videos.insert` (`LF_NO_SLOT`).
- A YouTube upload whose last chunk will not stop is no longer given up while YouTube holds the whole file. The uploader asks the upload session for its result on a fresh connection for up to 15 minutes and keeps the video when YouTube answers with it; a session missing bytes still fails as before (#764).

### Added

- `health check` rule 18 (`lf_slot_not_scheduled`): every booked long-form slot in the next 28 days is checked on YouTube each hour with the same test. A missing or wrong `publishAt` is set in place; a video that cannot go out at its slot, one YouTube is still processing 72 h before its slot, one still not public an hour after its slot, or a claim with no upload within 72 h of its slot files one incident and pushes once.
