## 200 - A heavy side job never runs while a render runs

On 2026-12-06 a render failed with ffmpeg "Cannot allocate memory" while a side job (a voice
test) held about 11 GB. That job had checked free memory once, at its start. Note 191 keeps a
render from holding back what does not conflict with it; this note covers the other direction:
work that can wait never takes memory a render needs. `gomoveshift/heavy_jobs.py` is the one gate.

**A side job takes the gate before it starts.** The gate is `heavy-job.lock` beside the shared
GPU lock (`GMS_HEAVY_JOB_LOCK_PATH` to move it). A side job is refused (exit 75, EX_TEMPFAIL)
while any render runs, while free memory (`MemAvailable`) is under `GMS_HEAVY_JOB_MIN_FREE_MIB`
(default 4096), or while another side job holds the gate: one heavy side job at a time.

**The check never stops while it runs.** The job runs as a child in its own process group under a
supervisor that checks every `GMS_HEAVY_JOB_POLL_S` seconds (default 2). When a render starts or
free memory falls under the headroom, the group gets SIGTERM, then SIGKILL after
`GMS_HEAVY_JOB_GRACE_S` (default 10). The supervisor exits 75 and writes why (`cause`: `render`,
`memory`, `busy` or `signal`; `reason`; `how`: `terminated` or `killed`) to
`heavy-job.lock.last-stop.json`, and to `GMS_HEAVY_JOB_STOP_RECORD` when the caller set one.

**A render never waits on a side job.** Every render claims the box first
(`heavy_jobs.claim_for_render`): `acquire_gpu_lock` does it for drives, day reels and host-worker
jobs, `cli.main` for the renders that take no GPU lock (`pipeline`, `process`, `batch`,
`journal-day`, `route-story-film`, `photos reel`, `photos daylight-timelapse`), and the
`python -m` render entry points in their `__main__` block. The claim
(`heavy-job.lock.renders/<pid>.json`) stops a running side job itself: SIGTERM to its
supervisor, SIGKILL to its group and supervisor once the grace (plus a second to reap) is up,
and the render goes on. The claim never raises and never waits longer than that. It is dropped
with the GPU lock (so a drive's Phase D uploads let side jobs run again) or when the command
returns. A render started inside a side job (its environment carries the gate holder's
`GMS_HEAVY_JOB_ID`) does not claim, so it never stops its own job.

**What counts as a render.** A live claim (pid and process start time checked), or this
pipeline's holder of the GPU lock or a share slot whose pid is alive and started before it took
the lock. Local inference holding the GPU lock is not a render. A claim, gate or lock a dead
process left (or a pid since reused) is ignored and claims are pruned, so nothing stale blocks a
side job.

**Which jobs are side jobs.** Every CLI command is classified in `heavy_jobs.py`:
`GPU_LOCK_RENDERS`, `RENDER_COMMANDS`, `SIDE_JOB_COMMANDS` or `LIGHT_COMMANDS`. Side jobs today:
`analyze`, `find-stops`, `narrate` (the owner-voice voice-over, note 199), `reel-audio`, `route-story-prepare`, `route-story-proof`,
`review-set render`, and `photos sort | ingest | develop | fetch-models | astro | astro-combine |
astro-inspect | night`. `cli.main` re-runs each under the gate. Daily posting paths (`photos
generate`, `photos publish`, the queue) stay light so posting never stops while drives render.
A job outside the CLI (a voice test, a model export) runs as
`python -m gomoveshift.heavy_jobs run --label NAME -- CMD...`, or a script calls
`heavy_jobs.ensure_supervised(label)` first (`route_story/continuity.py` does; `tools/export_realesrgan_onnx.py` is still to do, since a change under `tools/` waits for an enforcement-maintenance approval).
`python -m gomoveshift.heavy_jobs status` prints the renders, the side job, memory and the last
stop, read-only.

**Stopped work comes back.** The host worker sends a side-job request without the GPU lock: its
launcher waits out a render as long as `GMS_GPU_LOCK_WAIT_S`, then the request goes back to
`pending` (`queued`, with a `waiting` note), and a job stopped for a render or memory does the
same; a stop by signal (a cancel) does not. A console night project whose worker was refused or
stopped for a render counts as a wait, not a crash, so no restart is spent on it.

Guards: `tests/test_heavy_jobs_gate.py`. Behaviour: refused while a render runs; a render
starting mid-job stops it within the grace (also a child ignoring SIGTERM, and a hung
supervisor); the watchdog alone stops a job when a render appears; memory under the headroom
stops a job; no render lets it run; stale claims, locks and reused pids never block. Source: every
CLI command, `python -m` entry point and heavy-library module (torch, onnxruntime, whisper,
rawpy...) is classified, render and side entry points call the gate, `acquire_gpu_lock` claims
and `release_gpu_lock` drops, and a heavy script in `tools/` or `bin/` runs under the gate.
