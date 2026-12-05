### Fixed

- `queue recover-terminal` (and the automatic Instagram replacement) no longer refuse a row
  with "remote scan of 50 media does not reach back to the row's creation". The duplicate scan
  now follows Graph's paging cursor until it reaches the row's creation, the account runs out,
  or 500 media are read; only a scan stopped by that cap still refuses.
