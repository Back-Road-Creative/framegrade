### Fixed

- Every schedule, report and page uses the brand's configured time zone (`seo: cadence: timezone:` in `brand.yaml`): the slot store mirror, the Facebook plays series, the evidence export, the console's queue days, Schedule and Status pages, the phone push and the publish plan no longer carry a fixed New York zone. A guard test fails on any fixed zone in package or tool code.
- The operator hold also stops the `publishAt` writes on private scheduled long-forms (Phase D's read-back, health rule 18 and a replace's advance): a held one is left as it is and reported held.

### Added

- `journal-day --apply --draft` saves the day as a draft the website keeps off the public page until approval, and says so only when the site's read-back shows it kept the draft. Without the flag every save stays public.

- `health check` rule 21 (`brand_time_zone_missing`) and rule 22 (`reel_flag_cannot_render`): a brand with no readable time zone, or a host that cannot draw a day reel's flag (it names what is missing), is an incident pushed the first tick it is seen, instead of posts silently stopping.
