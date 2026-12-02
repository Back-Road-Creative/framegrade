### Fixed

- A drive titled with the date `_cross_drive_dated` adds, such as "County Cork, Ireland
  (Sep 19, 2025) in 4K", was refused by its own final-text review as
  `name_unbacked:title:sep`: the month word counted as a place nothing backs. The month is
  now accepted when the title ends in exactly the suffix the LF's own recording date makes,
  at review and again at upload. Another day's month, a full month name, or any other
  unbacked word still refuses, and Shorts keep their own stamp check.
