### Added

- A reel that goes `failed_permanent` on Instagram now gets one replacement row on its own.
  Each `dispatch-queue --apply` pass runs `queue recover-terminal`'s Instagram gates (old
  container gone, no duplicate on the account, media deliverable, privacy) on every non-shadow
  Instagram failure from the last 7 days that has no recovery row, and queues one new row in
  the next free Instagram slot (`IG_REPLACE` line). A replacement that fails too is not
  replaced again: one automatic replacement per original, then it is a person's
  (`QUEUE_SLOT_SKIPPED` names it). A refused gate prints `IG_REPLACE_REFUSED` and is tried again next
  pass until the failure leaves the 7-day window.
