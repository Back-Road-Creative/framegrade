### Added

- `day-reels render-clip` and `enqueue-asset` run every refusal check (quote source, place, render receipt, each platform's limits, the owner's words) before any work and refuse once, listing every fault with its fix. `--check` on both prints `ready` or the faults and stops (exit 0 or 2) without rendering, writing a bundle or opening the queue. A quote source already verified for the reel is reused from its receipt or request file, never fetched again. `render-clip` takes `--reel-platform` (default all three) for the limit check.
- `enqueue-asset` stores the publish plan's absolute path. A relative `--bundle-dir` was stored as given; the drain runs from the service directory, could not read the plan, and held the post at its slot (Day 21 Facebook reel, 2026-12-08).
