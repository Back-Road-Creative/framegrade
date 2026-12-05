### Added

- `publishing/post_receipt_readers.py`: the proof receipt's read-only platform readers (Facebook and Instagram Graph, YouTube Data API) and its visual proof, an overlay check, not a platform screenshot: the frame at 3 s of the file the platform serves for the post, or of the uploaded render once its sha256 matches the publish record (YouTube serves no file; Meta omits a video's file for licensed audio), with the bottom overlay band and, once `day_reels.safe_zone` is there, the text safe box drawn on it.
