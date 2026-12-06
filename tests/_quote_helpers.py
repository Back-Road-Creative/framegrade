"""Test fixture helper: a day-reel quote source record that passes ``reel_quote.problems``.

Placeholder attribution only (no real song, poem or lyric): the gate checks the
record's shape, rights, cap and verification, not who the author is.
"""

PLACEHOLDER_URL = "https://example.org/placeholder-verse"


def quote_source(**over) -> dict:
    """A verified, attributed, public-domain placeholder source for any quote text."""
    source = {
        "kind": "song_lyric",
        "tier": "irish_songwriter",
        "author": "Test Songwriter",
        "work": "Placeholder Air",
        "rights": "public_domain",
        "source_url": PLACEHOLDER_URL,
        "themes": ["sea", "road"],
        "places": [],
        "shows": ["sea"],
        "fits": ["sea"],
        "verified": {
            "url": PLACEHOLDER_URL,
            "sha256": "0" * 64,
            "checked_at": "2026-12-06T10:00:00+00:00",
        },
    }
    source.update(over)
    return source


def quote_record(text: str, **over) -> dict:
    """``quote_source`` as a picked record (``reel_quote pick --out``), with its words."""
    from gomoveshift.publishing.reel_quote import RECORD_SCHEMA

    return {"schema": RECORD_SCHEMA, "text": text, **quote_source(**over)}
