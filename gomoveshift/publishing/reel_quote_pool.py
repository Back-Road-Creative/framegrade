"""The curated pool of on-screen Irish quotes, and the brief the AI suggests more from.

Public-domain lines only. Every line here was checked word for word on its cited page
when it was added (Dec 2026), and ``reel_quote.pick`` checks it again on that page
before it is used, so a line whose page changed is left out, never shown unverified.
No copyrighted lyric is kept in this repository: Dave King's and Christy Moore's own
songs (and any other copyrighted line) are suggested at run time with their source page
and verified there (``reel_quote.verify``), limited to one short line.
"""

from __future__ import annotations

import json

from .reel_quote import (
    COPYRIGHTED_MAX_WORDS,
    MAX_WORDS,
    OWN_SONG_ARTISTS,
    PERFORMERS,
    RIGHTS,
    SOURCE_KEYS,
    SOURCE_KINDS,
    TIERS,
)

#: Public-domain lines, each with its source page. ``themes``: what in a clip it suits.
#: Only lines that fit the screen with their attribution (``tests/test_reel_quote.py``).
LINES = (
    {
        "text": "Where the Mountains o' Mourne sweep down to the sea",
        "kind": "song_lyric",
        "tier": "irish_songwriter",
        "author": "Percy French",
        "work": "The Mountains of Mourne",
        # French died in 1920. The year is left out: sources differ on it.
        "rights": "public_domain",
        "source_url": "https://en.wikipedia.org/wiki/The_Mountains_of_Mourne",
        "themes": ["mountains", "sea", "coast", "hills", "shore"],
        # The places its words and title name: shown only on a clip in their county.
        "places": ["Mountains of Mourne"],
    },
    {
        "text": "I will arise and go now, and go to Innisfree",
        "kind": "poem",
        "tier": "poet_author",
        "author": "W. B. Yeats",
        "work": "The Lake Isle of Innisfree",
        "year": 1890,
        "rights": "public_domain",
        "source_url": "https://en.wikisource.org/wiki/The_Lake_Isle_of_Innisfree",
        "themes": ["journey", "road", "island", "lake", "travel"],
        "places": ["Innisfree"],
    },
)

#: Where to look for ``performed_original`` lines: songs Christy Moore performs whose
#: original Irish songwriter's words are public domain. No lyrics here.
SONGS = (
    {
        "work": "Spancil Hill",
        "author": "Michael Considine",
        "performed_by": ["Christy Moore"],
        "note": "Considine died in 1873; Christy Moore recorded it on Prosperous (1972) "
        "with changed words: only a line in Considine's own words is public domain.",
        "source_url": "https://en.wikipedia.org/wiki/Spancil_Hill",
    },
)


def suggestion_brief() -> str:
    """What the AI is asked for, once, before the Approve: candidates as a JSON list
    that ``reel_quote pick --candidates`` ranks with the pool. Code decides."""
    example = {k: "..." for k in SOURCE_KEYS if k in ("kind", "tier", "author", "work")}
    example.update(
        text="...", year=None, rights="...", performed_by=[], source_url="https://...",
        themes=["sea", "road"], places=[],
    )  # fmt: skip
    return "\n".join(
        [
            "Suggest short Irish quotes for a day reel's on-screen line, as a JSON list.",
            "Look at Irish musicians and songwriters as well as poets and authors. "
            "Preference order (the tier field), first wins when the fit is comparable:",
            f"  1. own_song: {' and '.join(OWN_SONG_ARTISTS)}'s own songs "
            "(Dave King of Flogging Molly).",
            "  2. performed_original: the original Irish songwriter (traditional or older) "
            f"of a song {', '.join(PERFORMERS)} perform; performed_by names the performer.",
            "  3. irish_songwriter: other Irish songwriters.",
            "  4. poet_author: poets and authors.",
            "Songs read plainer than poems and books: prefer a short, plain, relatable line.",
            f"kind is one of {', '.join(SOURCE_KINDS)}; rights one of {', '.join(RIGHTS)}.",
            f"A copyrighted line: at most {COPYRIGHTED_MAX_WORDS} words. Any line: at most "
            f"{MAX_WORDS} words, one sentence.",
            "source_url: an https page that prints the words exactly; they are checked "
            "there word for word, and a line not found there is dropped.",
            "author, work and year (where known) are shown on screen after the words.",
            "themes: plain words for what the line is about (sea, road, hills, rain...).",
            "places: every specific place the words or the song, poem or book title name "
            "(a town, townland, county, mountain, river, lake, cliff, island...), as written; "
            "[] when none. Not the country itself under any of its names, and not a common "
            "word such as the sea, the hills or the road. A line naming a place is shown "
            "only on a reel filmed in that place's county, so prefer lines that name none.",
            "Songs to look at for performed_original: "
            + "; ".join(f"{s['work']} ({s['author']})" for s in SONGS),
            f"Tiers: {', '.join(TIERS)}. One object per line, like:",
            json.dumps([example], ensure_ascii=False),
        ]
    )
