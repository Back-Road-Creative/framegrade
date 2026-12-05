### Added

- `publishing/post_receipt.py`, the first part of the post-publish proof receipt: what the queue says about a posted item. Which row counts per platform, the id each platform knows the post by (YouTube's video id, an Instagram photo's media id), what was approved (the signed photo-post request, else the publish record; for YouTube the Waypost-reviewed description the adapter actually sends) and the journal day the item links. Local reads only; nothing calls a platform yet.
