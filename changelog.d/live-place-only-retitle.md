### Added

- `gomoveshift queue live-lead-worklist --out PATH.csv`: a `tools/retitle_apply.py` worklist
  for published YouTube reels whose live title names only a place. Drive Shorts get the drive
  lead; asset reels get a feature from owner notes or are listed unfixable; unreadable sidecars
  and published Instagram captions (no edit client) are named.
- `tools/retitle_apply.py` refuses a `place-only-lead` row whose suggested title still names
  only a place.
