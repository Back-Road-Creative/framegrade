### Fixed

- A long-form title dated to tell it from another drive's video of the same place no longer fails its own final-text review on the month word. The reviewed title is the assembled one, where the date sits before " in 4K" (and before any "(Part k of K)"), so the 0.3.203 check for a title that ends in the date never matched: Old Head Courtmacsherry, "County Cork, Ireland (Sep 19, 2025) in 4K", still refused `name_unbacked:title:sep` on 0.3.206. Another day's month still refuses.
