### Added

- Reels are kept at least 2 hours apart on each platform
  (`day_reel_schedule.REEL_SPACING`): the day-reel slot finder skips any slot that
  close to a queued reel (now any short, not only day reels), and queue-time
  refuses a reel booked inside the gap on a hand route (an alert on a pipeline
  route), naming the other reel and the earliest allowed time.
