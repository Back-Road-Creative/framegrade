### Fixed

- An Instagram reel whose upload got rupload's `ProcessingFailedError` (Meta's ~33 s processing limit) had its container thrown away, though Meta usually finishes that same container seconds later; reel 404 failed six passes running this way. The adapter now keeps the container, checks its status for up to a minute, sends the same bytes into it once more if it is still processing, and publishes it once it reads FINISHED. Only if it never finishes does the try start over on a fresh container, as before.
