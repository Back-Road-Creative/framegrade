### Fixed

- Antigravity (`agy`) as the journal-day writer now answers: it no longer runs in plan mode (which returned an empty draft), sends the research, draft or sentence-rewrite answer format, pins the model (`GMS_AGY_MODEL`, default `gemini-4-hydrogen-high`), locks out paid credits and shell commands, drops the API-key and Google Cloud variables from its process, deletes each call's conversation, and ignores search-redirect sources.
