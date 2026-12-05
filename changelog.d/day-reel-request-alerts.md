### Fixed

- A day reel that `day-reels --apply` refuses (a failed privacy render, text that cannot be burned, location metadata left in) is now pushed to the phone on that run, and one held before queueing (no journal link, the day not public, the photo post not live, privacy models unverified) once the hold has lasted two hours. Before, a refusal only printed a cron-log line and a hold raised an incident after 24 hours, so a reel could miss its slot with no one told. Each is pushed once, retried until delivered.
