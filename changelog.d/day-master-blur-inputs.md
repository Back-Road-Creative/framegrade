### Fixed

- A cached day master is reused only when it was blurred under the same blur inputs: the `.blurred` marker now records a fingerprint of every `drive.blur_*` setting, the detector models and the mask renderer, and a master marked under other inputs (or by an older marker) is re-encoded.
