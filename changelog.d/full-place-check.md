### Fixed

- A queued Short whose title or on-screen label names a town the clip never reaches (a townland off the road, a same-name beach, the parent drive's destination) is now held right before upload. The gate reruns the render's 0.5 km place rule from the clip's own GPS; a Short with no GPS must carry its county or a dated label.

### Added

- `gomoveshift queue check-place-labels` lists the queued posts that check would hold, and why, without changing anything.
