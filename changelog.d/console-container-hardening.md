### Security

- The console container now drops every Linux capability, sets `no-new-privileges`, and runs on a read-only root filesystem, with tmpfs only for `/tmp` and the console user's `~/.cache` and `~/.local`. The base image in `console.Dockerfile` is pinned by digest, so a rebuild no longer picks up whatever `python:3.12-slim` points at that day.
