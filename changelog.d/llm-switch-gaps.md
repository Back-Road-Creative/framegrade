### Fixed

- `journal-day --ai api` with `draft=gemini` or `draft=chatgpt` (flag or `GMS_LLM`) is now refused before any work instead of silently drafting on Claude; the API path never calls another vendor. `journal-day --llm captions=...` is refused too, since journal-day writes no photo captions.
- The weekly photo captions take `gomoveshift photos generate --llm captions=PROVIDER` (over `GMS_LLM`).
- Gemini and ChatGPT (Codex) replies are parsed strictly: an unrecognised output shape stops the step with an error naming the provider, and missing token counts show as "not counted", not 0.
