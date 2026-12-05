### Fixed

- A render queued behind another one never shared the GPU when started by cron, the health
  tick or a service: their PATH lacks WSL's `/usr/lib/wsl/lib`, so the free-VRAM check could
  not run `nvidia-smi` and read "unknown". The check, and the host worker's GPU check, now
  fall back to WSL's `nvidia-smi` when it is not on PATH.
