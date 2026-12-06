"""Instagram refuses a post with more than five hashtags (since December 2025).

Every Instagram caption generator caps at ``INSTAGRAM_MAX_HASHTAGS``; the
Instagram client never trims (its duplicate check compares the live caption
with the one it sent), so the cap has to hold where captions are made."""

from __future__ import annotations

import ast
from pathlib import Path

from gomoveshift.journal_day import ai, build
from gomoveshift.pipeline.text_format import INSTAGRAM_MAX_HASHTAGS, cap_hashtags, hashtags_in
from gomoveshift.publishing import day_reels

REPO = Path(__file__).resolve().parents[1]


def test_the_cap_is_five():
    assert INSTAGRAM_MAX_HASHTAGS == 5


def test_cap_hashtags_keeps_first_five_wherever_they_stand():
    text = "Body text.\n\n#A #B #C #D #E #F #G\n\nFull story at the link in our bio."
    assert cap_hashtags(text) == (
        "Body text.\n\n#A #B #C #D #E\n\nFull story at the link in our bio."
    )
    assert cap_hashtags("x #A #B") == "x #A #B"  # untouched under the cap
    # a number sign is not a hashtag; a repeat of a kept tag is not a new one
    assert cap_hashtags("Stop #2 #A #a #B #C #D #E #F") == "Stop #2 #A #a #B #C #D #E"
    # a line left holding only removed tags collapses
    assert cap_hashtags("x\n\n#A #B #C #D #E\n#F #G\n\nend") == "x\n\n#A #B #C #D #E\n\nend"


def test_day_reel_instagram_caption_is_capped():
    caption = (
        "Fanad Head in the wind.\n\n#Ireland #Donegal #Fanad #Lighthouse #Atlantic #Coast #Wild"
    )
    out = day_reels.reel_caption(caption)
    assert len(hashtags_in(out)) == INSTAGRAM_MAX_HASHTAGS
    assert out.endswith(day_reels.BIO_LINE)
    assert hashtags_in(out)[0] == "#Ireland"


def test_journal_instagram_caption_is_capped_facebook_is_not():
    draft = ai.Draft(
        heading="Day 6",
        paragraphs=[],
        place_line="County Donegal and County Sligo",
        social_text="A long day on the coast.",
        country="Ireland",
        region="Donegal",
        area="Wild Atlantic Way",
        more_regions=["Sligo", "Leitrim", "Mayo", "Galway"],
    )
    out = build.captions(draft, "ireland-2026-11", 6)
    ig = hashtags_in(out["instagram"]["caption"])
    assert len(ig) == INSTAGRAM_MAX_HASHTAGS
    assert ig[0] == "#Ireland"  # the country tag still leads
    assert len(hashtags_in(out["facebook"]["caption"])) > INSTAGRAM_MAX_HASHTAGS


def _int_args(path: Path, func_attr: str) -> list[int]:
    tree = ast.parse(path.read_text())
    found = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == func_attr
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "instagram"
        ):
            for kw in node.keywords:
                if kw.arg == "limit":
                    found.append(kw.value)
    return found


def test_short_instagram_caption_uses_the_constant():
    """Mechanical gate: the Instagram call of ``_platform_hashtags`` passes the
    shared constant, never a literal that could drift above Instagram's cap."""
    limits = _int_args(REPO / "gomoveshift/pipeline/social_generator.py", "_platform_hashtags")
    assert limits, "no Instagram _platform_hashtags call found"
    for value in limits:
        assert isinstance(value, ast.Name) and value.id == "INSTAGRAM_MAX_HASHTAGS"


def test_instagram_first_comment_uses_the_constant():
    src = (REPO / "gomoveshift/pipeline/social_generator.py").read_text()
    assert "hashtags[:INSTAGRAM_MAX_HASHTAGS]" in src
    assert "hashtags[:15]" not in src
    orchestrator = (REPO / "gomoveshift/pipeline/photos/orchestrator.py").read_text()
    assert "cap_hashtags(" in orchestrator
