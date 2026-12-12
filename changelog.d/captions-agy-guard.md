### Fixed

- `photos generate` and `photos batch` run the Antigravity `llm-check` before any photo is selected when captions are set to Antigravity, and exit 76 with its JSON line when the check fails (AI credits on, a Google Cloud project or model provider set, or quota used up), as `journal-day` does.
