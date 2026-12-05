### Added

- `publishing/post_receipt_store.py`: when an item's proof receipt is due (every Facebook/Instagram/YouTube row finished, 10 minutes settled, first comments and story marks done, or 6 hours whatever is outstanding; route-agnostic, by `deliveries.status` alone), where it goes (`<storage>/post_receipts/<item>.json` and `.txt`, the `post_receipts` table; one per item, never a second) and its alerts (`post_receipt_alerts`, one `receipt_red` per red platform in the `gms.queue_alerts/v1` field shape, pushed through the caller's `send`). It never changes a delivery row.
