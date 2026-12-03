### Fixed

- `health heal --recipe <resume.json>` now resumes from the recipe it names. A drive first registered from another stage root kept that old path, so Galley Head's resume ran the `~/.cache` recipe without the `--shorts-target 7` the C: recipe carried (2026-12-02). The row keeps its attempt history.
