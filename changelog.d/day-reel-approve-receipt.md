### Fixed

- `day_reel_gate.approve()` now checks the signed day-page receipt itself (`page_evidence`), so a caller other than `day-reels record-approval` can no longer approve a reel with free-text evidence.
- A queued day reel with no Approve now pushes "needs your Approve on the day page" with its journal day link on the first drain that sees it, and once more when its slot is two hours or less away. It uses the existing `day_reel_held` push and is marked only when delivered.
