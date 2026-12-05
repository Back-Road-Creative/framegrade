### Added

- Every `dispatch-queue --apply` pass now writes the proof receipt of each item that has finished posting, on every route (the drain, the reconciles, the already-live check, a console confirmation, the photo deliveries, and the photo post's own spool when `GMS_PHOTO_POST_QUEUE_DB` names it), and pushes each red one to the phone at once (`post_receipt_red`). The summary line adds `receipts_written`, `receipts_red` and `receipt_errors`. The step never fails the drain and never changes a delivery row. A guard test fails when a new route can publish a row the receipt does not know about.
- `gomoveshift queue receipt <item|--latest> [--json]` and `gomoveshift queue receipt-check <item> [--json] [--photo-post]` (a read-only re-check of an already-posted item; exit 1 when red).
