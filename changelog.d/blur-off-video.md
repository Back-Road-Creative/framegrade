### Removed

- Auto-blur is off for every video (blur disabled by owner 2026-12-05). `blur_gate.blur_required` is always false, so the day master, single-pass encode, inserts, preflight and calibration detect, mask and blur nothing, `BlurDetectionStage` never runs, and no gate waits for a mask. The detection and proof code stays, unarmed, to check a drive rendered while blur still ran. The `cached_day_master_blur` rehearsal drill is removed with the behaviour it tested.
