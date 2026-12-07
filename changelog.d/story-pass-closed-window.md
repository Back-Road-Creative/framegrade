### Fixed

- The hourly story pass no longer reads the publish plan of every reel ever posted. A post
  whose story window closed (`meta_surfaces.STORY_LIFETIME`) is left out before its plan is
  read, so a Sep 10 reel with a missing plan stops being reported as a story error every hour.
  `queue share-story` still finds any live post. The docs now give the story window as
  24 hours, matching `STORY_POST_WINDOW`.
