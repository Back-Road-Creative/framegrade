### Added

- `gomoveshift rehearse` runs one day reel end to end on a copy of the posting machine's data at a simulated clock, with only the last network call faked: nothing is posted, uploaded or deleted. It refuses the live queue and reports each step, what each platform would have received and every alert.
- `gomoveshift drill <name>|--all` runs the drills on the same copy, each on its own copy, and reports the fault, the expected and actual result and the alert text; drills whose code has not landed are listed as pending. `docs/rehearsal.md` is the runbook for the posting computer.
