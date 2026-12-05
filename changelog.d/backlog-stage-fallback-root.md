### Fixed

- `health backlog` no longer refuses a fresh run whose stage disk is short while another disk has room: it stages on the first stage fallback parent with room (`--stages-fallback-root`, `GMS_STAGES_FALLBACK_ROOTS`, default the pipeline's cache home), linked from `<stages root>/<project>`. A prior run's stage root is never moved; a dry run creates nothing.
