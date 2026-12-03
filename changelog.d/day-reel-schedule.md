### Changed

- A day reel is booked about 3 hours after its day's photo post went live, at the first brand shorts hour after that (`seo.cadence`, its own time zone), never "now"; it waits, held with a reason and a health incident after a day, while that post is not live or its time can't be read (`GMS_PHOTO_POST_QUEUE_DB`). A Drive request's `at` is only the earliest time.
- A day reel no longer waits behind a backlog render's GPU lock: its privacy render runs on the CPU in a child process, and the render keeps the card.
