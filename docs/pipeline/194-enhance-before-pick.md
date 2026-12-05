## Photos enhanced before the pick; phone clips stabilised and graded

The owner's rule (2026-12-05): a journal day's photos are enhanced (clarity,
sharpness, colour, contrast, lighting) before the best ones are picked, and the
phone videos used in day reels are stabilised and enhanced. Both are measured and
deterministic: no model runs and no detail is invented.

**Photos (`journal_day/enhance.py`).** Every photo in the day's folder is developed
once, before `photos.measure` scores it. The develop is the photo pipeline's own
(`pipeline/photos/develop.py`): decode, denoise only where noise is measured, the
grade engine in photo mode (exposure, contrast curve, white balance, saturation),
sharpen last on the graded frame. Clarity, the local-contrast stage, is an operator
knob that is off by default and has no measured setting, so it is not applied. The
developed file in `<out>/enhanced/` is then the one file the day uses for pixels:
it is scored (sharpness, exposure, colour, look-alikes, faces), sent to the drafting
model, exported to the website and Instagram picks (`photos.export_jpeg`: resized, no
EXIF, so no GPS), and planned into the photo reel's stills as is
(`reel_plan.make_plan(..., pixels=...)`, `hud._load_pregraded_still`): one grade per
photo, never two. The original keeps what is not pixels: its EXIF time, GPS and
camera, its sha256 and its name. A developed file is cached under a key of the
original's content and `develop_cache_key` (which carries `DEVELOP_ALGO_VERSION`),
so a re-run develops nothing new and a code or photo change develops it again; files
a run did not use are removed. A photo nothing can open is skipped as before; one
that opens but cannot be developed blocks the day with an error naming it, before
any model call, and nothing is published raw (`photos.pixels`). The method is one
function, `enhance.ENHANCER(path) -> (identity, render)`, so another can be swapped
in without touching the plumbing.

**Phone clips in day reels (`publishing/day_reels.prepare_phone_clip`).** Between a
phone clip's place check and its privacy render, two steps, each one function:
`stabilise_phone_clip` (`stabilize.stabilise_clip`: the vidstab two-pass, kept only
when `judge_stabilisation` finds the shake residual fell and the borders stayed
clean; otherwise the clip goes on as shot and the reason is recorded) and
`grade_phone_clip` (`clip_grade.grade_clip`: frames sampled across the clip in its
probed range, one measured correction from `compute_correction` in video mode, baked
into a LUT with the measured denoise and sharpen, squeezed to limited range). An HDR
clip (PQ or HLG, or BT.2020 primaries) is not graded, since the grade is SDR BT.709;
the record says so. The site text, title card, quote and place are burned after
both, in `_default_renderer`, so no overlay shakes or is cropped. What both steps
did is the reel evidence's `picture` (in `day_reel_receipt.json`). Photo reels skip
both: their stills were enhanced when the day was built.

**Refusals.** An ffmpeg without libvidstab raises `StabilizeUnavailableError` before
any encode, and the reel is held (not refused) with the reason on its outcome line,
so the next hourly run tries again once ffmpeg is fixed. `gomoveshift doctor` fails
`day_reel_picture` on such a host (`preflight.check_day_reel_filters`: vidstabdetect,
vidstabtransform, lut3d), so it is found before posting day. A vidstab or grade
encode that fails refuses the reel, as a failed privacy render does; nothing is
queued unstabilised or ungraded by accident.

**Cost.** Developing is per photo and dominated by the measured denoise, which only
runs when the frame is noisy; a re-run of a day costs a decode per photo (the cache
key needs the measured params). A phone clip costs a vidstab analysis pass, one x265
encode when the stabilised clip is kept, and one x265 encode for the grade.
