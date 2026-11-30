### Fixed

- 200-megapixel phone photos open again. Pillow's default size guard refused them, so journal-day photo picks and the used-photo ledger skipped those originals. The package now allows up to 210 MP without a warning; anything past 420 MP is still refused.
