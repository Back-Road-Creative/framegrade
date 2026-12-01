### Added

- `gomoveshift queue attest-bracket-place --sidecar PLAN --before-gpx A --after-gpx B --authorized-by TEXT --statement TEXT [--lf N] [--apply]` records a person's word for a GPS-less drive's bracket gap. The bracket is still computed from the two GPX files by the geocoder; the word only lets a county or state stand when the gap is past its 36 h cap, up to 72 h. It writes the record into the plan and its LF sidecars (each original kept as `<name>.pre-attest`); `queue sync-bracket-short-text` then rebuilds the Shorts' text.
- `gomoveshift queue restore-cancelled --id N --authorized-by TEXT [--sidecar-dir DIR] [--apply]` puts one cancelled, never-uploaded YouTube Short back at its own slot. It refuses unless the slot is at least an hour away, no other YouTube row holds that hour, and the Short now passes the pre-upload place check.

### Changed

- A county bracket with no state (such as "County Cork, Ireland") now titles a Short "County Cork"; the full label stays in the description.
