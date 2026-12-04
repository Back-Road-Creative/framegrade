### Fixed

- `health publish`, and the hourly tick's publish retry, now refuse a drive under an operator `no-auto-resume` hold, as `health heal` already does. Galley Head's two long-forms landed on YouTube with no receipt (#752), and the retry would have uploaded them again as soon as its re-audit passed. The hold now keeps it where it is until the receipts are recorded.
