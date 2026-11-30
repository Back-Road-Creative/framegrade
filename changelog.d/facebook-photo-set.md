### Added

- `FacebookPhotoSetDelivery`: one Facebook Page post with 2 to 10 approved photos (a journal day's gallery). Photos upload unpublished, then one `{page}/feed` write attaches them; every write is checkpointed first and a lost answer holds the delivery instead of posting again. New client calls `create_feed_post` and `read_feed_post`. Unwired: the media bridge injects it. See `docs/facebook-page-photo-set-delivery.md`.
