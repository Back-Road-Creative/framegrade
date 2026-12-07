### Fixed

- A `journal-day` rerun into the same `--out` folder keeps the last draft (`draft.json`) while the notes and photos are unchanged. A facts line you add clears a flagged sentence with no model call; sentences still flagged are rewritten alone and every other sentence stays as it was, so a rerun no longer brings a new batch of invented words. `--fresh-draft` writes the text from scratch. The preview says "draft: kept from previous run", "draft: kept, N sentences rewritten" or "draft: written fresh".
