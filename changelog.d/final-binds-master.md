### Fixed

- A rerun that rebuilds the day master (for example blur on to blur off) now re-burns every long-form and superlong part cut from it. Before, the "final is fresh" check compared only the burned text and segment windows, so the old finals were kept byte for byte (Galley Head, 2026-12-06: the blur-off rerun shipped both blurred long-forms). Each final's stored fingerprint now includes the master's size and modified time. The first run after this change re-burns existing finals once.
