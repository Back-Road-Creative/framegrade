### Fixed

- journal-day: a failed `claude -p` cleanup call now says why (the reason is in its JSON reply, not stderr) and still records the tokens it used, or a not-counted line when there is no reply.
