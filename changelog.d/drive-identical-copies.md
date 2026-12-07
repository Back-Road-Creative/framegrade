### Fixed

- Byte-identical copies of a Drive file with one name (same `md5Checksum` and size, the usual re-upload) now count as one file. The upload gate, the existing-copy lookup, and the journal-day photo and GPX reads use the oldest copy (then the smallest id) and log the extra copies' names and ids at WARNING, so a run no longer waits for the owner to delete them by hand. Copies whose contents differ, or that have no `md5Checksum` (a Google-native file), are still refused and named. Day-reel request names are unchanged: their listing carries no hash.
