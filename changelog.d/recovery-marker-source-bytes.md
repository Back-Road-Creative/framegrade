### Fixed

- A resumed drive whose finished days were recovered from disk got no disk credit for them, so the staging check demanded space for the whole trip again (Galley Head: 362 GB for 120.7 GB of footage, with the only day already done) and refused to start. The recovery marker now records the bytes of the day's staged episodes, and the check subtracts them like any other finished day.
