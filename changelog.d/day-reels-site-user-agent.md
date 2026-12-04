### Fixed

- day-reels held every reel as "no journal day link": gomoveshift.com answers HTTP 403 to urllib's default `Python-urllib/3.x` agent on both `/journal-trips.json` and `/api/journal/<trip>`. Both reads now send `User-Agent: gomoveshift-day-reels`.
