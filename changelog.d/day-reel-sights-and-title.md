### Added

- Sights card (owner, 2026-12-06): a day reel request's `sights` (`journal-day --reel-sights "Assaranca Waterfall and Granny's Pass"`) is the opening card's words over the flag in place of `Day N`, on one line or two, never shrunk under the readable floor. The card may not point to another time ("coming up", "next", "later": `reel_sights.time_word_problems`) nor name another county. The sights lead the YouTube title (`Day N: <sights>, <place>`) and the Facebook, Instagram and YouTube texts.
- Shots (`journal-day --reel-shots shots.json`, a mixed reel's `[{start, end, label}]`): the card must name the shot under it (`reel_sights.card_shot_problems`), and a reel with shots and a quote names the shot the quote goes over (`--reel-quote-shot`): the quote is centred there, never across a cut and never under the card (`reel_sights.quote_start_for`). All refused before any render.
- Story version (`publishing/story_variant.py`): the feeds and YouTube keep the full reel; a Facebook or Instagram story of a reel past 59 s posts the same reel sped up evenly (pitch kept), made once beside the reel and remade when the reel changes. A reel that would need more than 2x is refused before render.
- `tools/adhoc/mixed_reel_adhoc.py`: the Day 21 one-off (clips whole, best photo per spot between them, the named clip slowed); its `shots` step writes the shots file from the approved plan.

### Changed

- A day reel's YouTube title is never only a place name (owner, 2026-12-06): it opens with `Day N`, then the sights, else the caption's first line or first sentence after the place line (`day_reels.day_reel_title`); a title that would still be only a place falls back to `Day N, <place>, GoMoveShift`.
