### Changed

- Renders waiting for the shared GPU now go in order of when their video is scheduled to post: the soonest post gets the card (or the share slot) next, a render with no known post date goes last, a day reel ranks as posting now (it posts today), and a render already running is never stopped. `drive --post-at` carries the time (backlog and heal launches pass the slot; it falls back to `--lf-publish-date`), and `health gpu-queue` prints who holds, shares and waits.
