### Changed

- `queue enqueue-asset` now pushes its refusals to the phone (one push per refused run, the
  day reels' channel), and `--at` is optional: omitted, it picks the next free brand shorts
  slot, prints it in the dry run and covers it in the review hash.
