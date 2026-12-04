### Fixed

- An Instagram container whose resumable upload broke off is dropped and the row goes back to the queue for a fresh container on the next pass, instead of being polled until it expired a day later. Containers whose upload completed are recorded, and only those are waited on.
