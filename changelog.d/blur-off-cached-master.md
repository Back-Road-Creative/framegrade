### Fixed

- A resume no longer reuses a cached day master that an earlier run blurred once blur is off.
  The master still carried its `.blurred` marker, so the reuse check passed and every long-form
  and reel cut from it stayed blurred. With blur off, a marked master is now re-encoded without
  blur, and the encode drops the marker.
