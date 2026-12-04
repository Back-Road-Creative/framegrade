### Fixed

- Day reels: the title card flag is drawn from flag pictures stored with the code (`gomoveshift/publishing/flags/`), so a host with no colour emoji font or no raqm still draws it. Since 0.3.212 the flag needed the Noto Color Emoji font on the host, and a posting machine without it held the reel. A test now fails if the flag ever reaches for a font again.

### Removed

- `$GMS_EMOJI_FONT`: no font is used for the flag.
