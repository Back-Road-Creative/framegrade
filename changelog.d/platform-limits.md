### Added

- One table of each platform's reel limits (`publishing/platform_limits.py`, every entry with its source). `enqueue-asset` and the day-reel enqueue refuse a file over any chosen platform's limit, listing each violation, and push the refusal once. Each queue pass parks a still-queued row that is over (`needs_operator`, one push), and the dispatch path checks again right before the Facebook, Instagram or YouTube upload.

### Changed

- The 180 s Short ceiling now reads from that table; YouTube behaviour is unchanged.
