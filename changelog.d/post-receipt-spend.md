### Added

- The proof receipt shows the day's spend on one line, read from the spend ledger `gomoveshift/spend.py` writes, by run id (`journal:<trip>/day-<N>`, from the item's day link): `Spend: ` and the ledger's own run summary, plus `journal_draft not counted (no line)` when the run has no draft line. With no ledger file, no day link or no line for the run it reads `Spend: not counted`. Nothing is estimated, and the spend never turns a receipt red.
