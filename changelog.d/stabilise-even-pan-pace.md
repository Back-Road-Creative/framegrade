### Changed

- The clip stabiliser now evens out an uneven pan, not only shake: a second, roughly 2 s smoothing of the camera path settles speed surges toward a constant pace. Each correction is clamped to the zoom margin (4 %, raised in steps to at most 8 % only when the corrections do not fit), so no edge shows. The judge measures pace unevenness next to the shake residual and treats a clip as needing work when either is over its bar; a steady clip is still left as shot. The stabilise record gains `input_pace`, `output_pace`, `trigger` and `zoom`.
