# Flag pictures

One PNG per ISO 3166-1 alpha-2 code (259 codes), used for a day reel's title card flag
(`day_reels.draw_flag`). They are stored here so a host draws the flag with Pillow alone:
no colour emoji font and no raqm text shaping.

They are the flag emoji of Noto Color Emoji 2.047 (Debian/Ubuntu `fonts-noto-color-emoji`),
drawn at the font's bitmap size (109 px) with Pillow and raqm, cropped to the flag. A code the
font draws as its "unknown flag" (the same picture as `ZZ`) has no file, so it gets no flag.

Noto Color Emoji is Copyright 2013-2017 Google Inc. The emoji images are licensed under the
Apache License, Version 2.0 (https://www.apache.org/licenses/LICENSE-2.0); the font under the
SIL Open Font License 1.1 (https://openfontlicense.org). Upstream:
https://github.com/googlefonts/noto-emoji
