# Day-reel rules

The owner's rules for a day's reel, each enforced in code and pinned by
`tests/test_day_reel_rules.py`. This page records the rule, where it is enforced and,
where one is known, the owner's reason. A rule with no recorded reason says so; no reason
is guessed here. Changing a value below is an owner decision, not a doc edit.

| Rule | What it says | Enforced in |
|---|---|---|
| R11 | A reel posts about 3 hours after its day's photo post went live (`PHOTO_POST_GAP`), at a brand calendar slot, never "now". It renders and queues at once; only its slot waits while the photo post time is unknown. | `publishing/day_reel_schedule.py`, `publishing/day_reels.py` |
| R2 | No two different reels go out within 2 hours of each other on one platform (`REEL_SPACING`). | `publishing/day_reel_schedule.py`, `publishing/queue_time.py` |
| R19 | A reel never waits behind a backlog render's GPU lock: its privacy render runs on the CPU. | `publishing/day_reels.py` |
| R6 | The place burned on a reel is checked against the clip's GPS (county by default). | `publishing/day_reels.py` |
| R26 | Every reel opens with its card (the day's date, never "Day N"); the card cannot be switched off, and a link with no day is refused. | `publishing/day_reels.py` |
| R4 | No country, no flag (never Ireland's by default). | `publishing/day_reels.py`, `journal_day/build.py` |
| R15 | The Instagram caption carries the bio line; Facebook and YouTube never do. A long caption loses body, never that line. | `publishing/day_reels.py` |
| R10 | A request that names no platforms goes to all three (Facebook, Instagram, YouTube); it may name a subset (`--reel-platform`). | `publishing/day_reels.py`, `publishing/day_reel_gate.py` |

## Reasons on record

- **R11 (3 hours after the photo post):** reason not recorded by the owner. The code
  comment quotes the owner only as "about 3 hours" (`PHOTO_POST_GAP`,
  `publishing/day_reel_schedule.py`). Do not infer one here; ask the owner if it matters.
- **R2 (2 hours between reels):** the owner, 2026-12-05: a reel needs 2 to 3 hours alone
  before the next one cuts it off (the Irish sheep reel got about 1,000 YouTube views fast,
  and the next reel probably cut it off). 2 hours is the lower bound.
- **R19, R6, R26, R4, R15, R10:** reason not recorded in the repo.

## Related

- When each reel is booked, and what holds it: `docs/social-publishing-queue.md`
  ("When it posts").
- How `journal-day` hands a reel over: `docs/journal-day.md`.
