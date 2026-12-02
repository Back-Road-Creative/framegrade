### Fixed

- A drive titled with the date `_cross_drive_dated` adds, such as "County Cork, Ireland
  (Sep 19, 2025) in 4K", was refused by its own final-text review as
  `name_unbacked:title:sep`: the month word counted as a place nothing backs. The 12 month
  words that suffix uses are now filler under the GMS text policy; a full month name or any
  other unbacked word still refuses.
