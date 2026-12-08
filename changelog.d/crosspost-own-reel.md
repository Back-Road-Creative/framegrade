### Fixed

- The "META AUTO-SHARE: Crossposted copy detected" alert no longer fires on the pipeline's own
  posts. A Facebook reel shows twice on a Page: under its video id and as a Page feed post that
  attaches the video. The check counted the feed entry as a second copy, so every reel since 12-04
  raised the alert. The feed read now gets each post's attached video, and a post is the pipeline's
  own when its id, or the video it attaches, is a feed post that any content in the pass recorded.
  Two posts that share a caption no longer flag each other. A real extra copy is still reported.
