### Fixed

- Shorts queued before the place-name gates still carried their old labels, such as
  "Sep 19, 1st stretch: 38 seconds, Ireland", and nothing re-read them before upload.
  The queue drain now re-checks every due row's title, place labels and bracket label
  just before it uploads, on every platform, and holds a row that names only a country:
  no upload, no attempt charged, one `delivery_place_label_hold` incident. The row posts
  once its text is fixed or it is cancelled.
