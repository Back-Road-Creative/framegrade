### Added

- Spend ledger: every model call (journal-day's text draft on either backend, each retry included, and every photo-caption call) writes its run ID, step, model, input and output tokens and reported cost to `<seo.storage_path>/ledger/spend.jsonl`, the file the proof receipt reads. Journal-day's run ID is the journal day's own name (`journal:<trip>/day-<N>`), and a day built with `--ai none` records a measured zero that is not a model call, so its `calls` total stays 0 and a gate can tell a cleaned day from one built without the model. `gomoveshift spend --run/--day/--month` prints the totals; a step that can't be measured shows as "not counted", never a guess.

### Changed

- Photo captions: `claude -p` now runs with `--output-format json` so the call's token usage can be recorded; the caption text is read from the reply's `result`.
