### Changed

- Every request to the GoMoveShift site goes through `gomoveshift/site_http.py`, which names the agent the site accepts (it answers HTTP 403 to Python's default agents): day reels, `journal-day`'s journal API and trip list, and the photo URL checks. A test fails when product code opens a URL with urllib anywhere else, outside a short allowlist of modules that never touch the site.
