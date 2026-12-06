### Removed

- Auto-blur is off for every still photo (blur disabled by owner 2026-12-05). The still-photo resizer, route-story gate and night private export/video pass pixels through; only EXIF/GPS is stripped.

### Fixed

- The publish gate no longer holds a delivery for a missing, inconclusive or failed privacy attestation, including rows already queued with no attestation file. `dispatch.privacy_hold_reason` and `queue_time._privacy_problem` return no hold. Non-privacy holds are unchanged.
