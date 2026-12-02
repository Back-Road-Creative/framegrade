### Fixed

- A large 4K reel's Facebook upload no longer times out on slow sends and starts again from byte 0. Each 16 KB block now gets a minute to go out instead of the 10 s connect bound ("The write operation timed out": one reel took 109 hourly drains, and the Day 17 reel failed three on 2026-12-02). When a send still breaks off, the upload reads how many bytes Facebook holds and carries on from there, up to five times, as long as each try gains bytes. An unreadable or impossible byte count fails the upload as before. (#758)
