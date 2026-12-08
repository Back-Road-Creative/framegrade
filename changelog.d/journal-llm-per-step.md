### Added

- Each model step of a journal day (`research`, `draft`, and the weekly photo `captions`) can run on Claude (default), Gemini or ChatGPT through that vendor's own signed-in command line (`claude`, `gemini`, `codex`): `journal-day --llm STEP=PROVIDER`, or `GMS_LLM` for the worker. An unknown provider or a missing command refuses before any work, and every provider's call lands in the spend ledger with the model it reported.
