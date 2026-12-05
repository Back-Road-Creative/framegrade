### Fixed

- An Instagram container whose resumable upload broke off is dropped and the row goes back to the queue for a fresh container on the next pass, instead of being polled until it expired a day later. Each container is recorded when created and marked when its upload completes; only one recorded as never uploaded is dropped, so a container still processing (or created before the record existed) is polled as before and never uploaded twice.
