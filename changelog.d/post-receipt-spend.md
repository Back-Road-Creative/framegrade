### Added

- The proof receipt shows the day's spend on one line, read by run id (`journal:<trip>/day-<N>`, from the item's day link) from `<seo.storage_path>/ledger/spend.jsonl`. Only measured calls are summed; a call without usage or a price, and the journal day's draft step when it has no line, is named as not counted; with no ledger file the line reads `Spend: not counted`. Nothing is estimated, and the spend never turns a receipt red.
