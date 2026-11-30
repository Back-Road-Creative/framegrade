### Fixed

- Instagram: when every upload try in a pass fails with Meta's `ProcessingFailedError` (Meta's own processing timing out at ~33 s, not a fault in the file), the delivery is retried on a later pass on fresh containers instead of failing for good. The row lets go of its abandoned container first, so the next pass never resumes one stuck `IN_PROGRESS`. The upload error no longer claims the container "has no bytes".
