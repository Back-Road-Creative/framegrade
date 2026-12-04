### Changed

- The place burned on a day reel is checked against the clip's GPS with the Shorts' rule; a place not at the clip, a bare country or no place at all shows the clip's county.
- Every day reel opens with its Day N card: `title_card: false` and a journal link without `#day-N` are refused, and custom card words must name the day.
- A day reel with no country gets no flag, never the Irish one.
- A day reel's Instagram caption carries "Full story at the link in our bio."; over 2200 characters the body is cut, never that line or the hashtags. Facebook and YouTube get the same words without that line.
- A day reel request no longer needs `platforms` (ignored if present): every reel goes to Facebook, Instagram and YouTube.
