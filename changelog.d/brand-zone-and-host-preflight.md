### Fixed

- Every schedule, report and page uses the brand's configured time zone (`seo: cadence: timezone:` in `brand.yaml`): the slot store mirror, the Facebook plays series, the evidence export, the console's queue days, Schedule and Status pages, the phone push and the publish plan no longer carry a fixed New York zone. A guard test fails on any fixed zone in package or tool code. `schedule_constants.EST`/`BRAND_TZ` read that zone at each use, so a running process follows a `brand.yaml` edit without a restart.
- A day reel waits while its journal day is not public on the site (a draft day waiting for its Approve, or one the site can't be read for), so its `#day-N` link never goes out before the page.
- The operator hold also stops the `publishAt` writes on private scheduled long-forms (Phase D's read-back, health rule 18 and a replace's advance): a held one is left as it is and reported held.

### Added

- `journal-day --apply` saves the day as a draft by default, so the day's one Approve on the phone makes it public and then posts the photos; the output says the photo post and any reel wait for that Approve. Whether the site has drafts is its own answer (a `draft` field on the save), never a host name: a site without drafts saves the day public and the output says so in one `WARNING:` line (exit 0). `--public` saves it public at once.

- `health check` rule 21 (`brand_time_zone_missing`) and rule 22 (`reel_flag_cannot_render`): a brand with no readable time zone, or a host that cannot draw a day reel's flag (it names what is missing), is an incident pushed the first tick it is seen, instead of posts silently stopping. Rule 22 runs its probe in the interpreter that draws reels (the code root's `.venv`) and records which one it checked.
