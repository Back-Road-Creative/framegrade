### Added

- `gomoveshift/spend_ledger.py`: `record_usage(run_id, step, model, usage, cost)` appends one JSON line per model call to `<seo.storage_path>/ledger/spend.jsonl` (or `GMS_SPEND_LEDGER`), with nulls wherever the call did not report a count or a cost; nothing is estimated. `journal-day` records each draft call under the day's run id (`journal:<trip>/day-<N>`), on the `api` and `claude-cli` backends, retries and declined replies included; a day built without AI records a zero line. The proof receipt reads the same file.
