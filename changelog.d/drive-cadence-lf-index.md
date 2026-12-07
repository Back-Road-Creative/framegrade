### Fixed

- The long-form drive Short cap (Instagram 1 a day, YouTube 1 every other day, Facebook none) now applies to Shorts queued under their base project name. It only matched `_lfNN` project names, which the queue never holds, so nothing was capped. A row now counts as a drive Short when its publish-plan sidecar record has an `lf_index` or `parent_lf_video_id`; a row whose sidecar cannot be read is logged and posts as before. Long-form Shorts queued for Facebook are no longer given a row there.
