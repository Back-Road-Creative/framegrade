### Fixed

- `queue live-lead-worklist`: a drive-lead retitle past YouTube's 100-character title limit
  drops closing hashtags (left to right, keeping each that still fits) instead of being refused;
  words alone past the limit are listed unfixable with that reason.
- `tools/retitle_apply.py` checks a title's hashtags against the row's new `plan_description`
  (the plan's YouTube description) instead of the live one-line description, which never has
  hashtags; the 2026-12-08 live run refused all 36 approved rows for that reason.
