### Added

- `gomoveshift rehearse` runs one day reel end to end on a copy of the posting machine's data at a simulated clock (the hourly day-reels, drain and health passes, the approval, the stories and first comments), with only the last network call faked: nothing is posted, uploaded or deleted. It refuses the live queue and reports each step, what each platform would have received and every alert. See `docs/rehearsal.md`.
- `gomoveshift drill <name>|--all` injects one failure into a rehearsal and reports the fault, the expected and actual result and the alert text; drills whose code has not landed are listed as pending.
