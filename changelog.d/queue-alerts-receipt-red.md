### Added

- `gomoveshift queue alerts [--json] [--kind receipt_red]` also lists every red proof receipt of an item that has posted, in the same `gms.queue_alerts/v1` field shape, newest first with the other kinds, for 7 days. Until the proof receipt (`publishing/post_receipt_store.py`) is in the tree the kind lists nothing.
