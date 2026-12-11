### Added

- `antigravity` is a writer choice for every model step (`--llm STEP=antigravity` or
  `GMS_LLM`). It runs Google Antigravity's own signed-in `agy` command in read-only
  plan mode, reads the photo sheet, and records its token counts in the spend ledger.
  An error reply is refused, never read as empty text.
