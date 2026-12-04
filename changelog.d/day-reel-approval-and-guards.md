### Changed

- A day reel posts only after the owner approves that render on the day page: Approve sends it to Facebook, Instagram and YouTube together; Discard cancels all three. Until then every due row is held, said in the journal and pushed to the phone once per reason.
- A day reel is never posted to fewer than all three platforms: a reel missing a platform's row, or with one cancelled or failed before any went out, is held.
- A day reel already live on a platform (posted by hand or another route) is found before the upload, each platform on its own, and closed with that post's link instead of posted again; a read that fails holds it, and a refused token on that read also pauses the platform. `day-reels already-posted` records one by hand.
- A day reel's journal day is checked public again at the moment it goes out.
- A Meta rate limit (codes 4, 17, 32, 613, and Instagram's publishing limit) is a throttle: no attempt charged, 15 minutes' wait, and Facebook and Instagram both stop for the rest of the pass.
- A day reel approved after its slot is not posted at once: at approval, or when the drain reaches it, it moves to the next free brand slot at least 3 h after its day's photo post, in the brand calendar's zone. The new slot shows on the day page and is journaled and pushed once; if no slot can be found it is held.
- Two day reels never share a slot: queuing and moving both skip a slot another day reel holds.
