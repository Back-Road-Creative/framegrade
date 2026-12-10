### Fixed

- The journal day no longer picks hand-held look-alike photos (the same scene a few steps or a slight turn apart, 18-30 pHash bits apart). `mark_duplicates` now also compares shots taken within 15 minutes of each other by structure (ORB match verified by RANSAC, or edge and colour layout) and keeps the best-scoring one. The used-media ledger match is unchanged.
