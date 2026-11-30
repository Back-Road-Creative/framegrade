## Reel sound check

Day reels keep their own sound, and the owner picks a reel's clips by content,
sound, sharpness, brightness and colours. Nothing measured the sound. The Day 15
recap (2026-11-30) went out with wind rumble as its loudest moment, a 38 dB drop
between clips and its last 4 s silent. `gomoveshift/pipeline/reel_audio.py` now
measures it, says what is wrong, scores it for a pick, and fixes what can be fixed
without changing the mix.

## What it measures

`measure_audio` runs ffmpeg three times over the sound: `ebur128` (integrated
loudness, loudness range, true peak), `silencedetect` at -80 dB for 1 s (stretches
with no sound at all) and `volumedetect` (sample peak and the share of samples in
the 0 dB bin), then the RMS of every 2 s window over the whole band and over the
band under 150 Hz.

## What counts as wrong

Fixed thresholds, in this order (`problems`):

| Problem | Rule |
| --- | --- |
| `no_audio` | no sound track |
| `near_silent` | integrated loudness under -40 LUFS |
| `clipping` | more than 0.1% of samples at full scale (an AAC file rings past full scale, so a run of equal samples does not survive encoding; the share does) |
| `wind_rumble` | any heard window (louder than -45 dB) whose band under 150 Hz is within 3 dB of the whole sound |
| `uneven_levels` | the loudest heard window more than 25 dB over the quietest window |
| `sound_cuts_out` | a stretch of at least 1 s under -80 dB |

`sound_score` starts at 100 and takes a fixed amount off for each (no sound 100,
almost silent 60, clipping 35, rumble 30, uneven 20, cuts out 20). The Day 15 reel
scores 30: rumble, uneven levels, and sound that cuts out.

## What the day-reel render does with it

`day_reels._default_renderer` measures the blurred render (`plan_reel_audio`) and
the site-text encode re-encodes the sound through `fix_filter`: a 2-pole high-pass
at 100 Hz (wind and handling rumble), then **one linear gain** toward -14 LUFS (where
the three platforms play short-form video), held under -1.5 dBTP and never more than
+12 dB. A hot reel comes down the same way. One gain for the whole reel keeps the
mix the owner heard: quiet passages are never lifted against loud ones, the same
reason the day master never boosts cab audio (`build_attenuate_filter`). So uneven
levels and dropouts stay as they are and are named instead: the outcome line says
`sound jumps between loud and very quiet; has stretches with no sound at all`, and
the receipt's evidence keeps `audio` (problems, what was left unfixed, score, the
filter, the measurements). An almost silent reel, or one that could not be measured,
keeps its sound as it was (`audio.checked` false says why). Sound never holds a reel.

## Picking clips

`gomoveshift reel-audio <clip>...` prints every clip's sound score, loudness and
problems, best first (`--json` for the rows), and exits 1 if any file could not be
measured. It reads only. The cure for uneven levels and dropouts is the pick: a
reel made of clips that each score well has neither.
