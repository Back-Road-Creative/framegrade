### Fixed

- The journal-day preview now shows the finished reel, not the raw mix. With
  `--reel-video`, the preview step renders the reel the way the queue does (stabilise and
  grade, then the title card with flag, place line, `gomoveshift.com` and quote) into
  `<out>/reel-preview/`, links it from `preview.html`, and records what it was rendered
  from in `reel-preview.json`. A reel that could not be rendered is shown as "not the
  finished version, not approvable". The hand-over to `day-reels` is refused unless the
  preview rendered it finished from the same video, title, place, flag and quote, and the
  request carries `preview_inputs_sha256`; `day-reels` refuses a reel whose inputs differ.
