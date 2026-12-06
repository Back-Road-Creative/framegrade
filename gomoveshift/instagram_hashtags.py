"""Instagram's hashtag cap: one number, one trim, one gate.

Instagram takes at most five hashtags per post (Instagram, 2025-12-18: "Instagram
will gradually update the number of hashtags that you can include in a caption
for a reel or post to five"). The Graph API reference's "30 hashtags" is stale.
The cap counts the whole post: the caption plus any first comment we post on it.
A story takes no caption.

* :data:`INSTAGRAM_MAX_HASHTAGS` is the one number. Nothing else may name an
  Instagram hashtag limit (``tests/test_instagram_hashtag_cap_source_gate.py``).
* :func:`cap_instagram_hashtags` / :func:`trim_instagram_caption` are what every
  builder of an Instagram caption calls: they keep the most specific tags (the
  ``keep_first`` place tags) and drop the rest, so a built caption is always
  within the cap.
* :func:`assert_instagram_hashtags_within_cap` is the publish-side gate: the CSV
  write, the enqueue, the delivery and the Graph call refuse an over-cap caption
  (plus first comment) instead of trimming it there.

Facebook and YouTube limits are not this module's business.

A leaf module (no package imports): ``pipeline`` and ``publishing`` both use it.
"""

from __future__ import annotations

import re
from typing import Iterable, Optional, Sequence

#: The most hashtags one Instagram post (caption plus first comment) may carry.
INSTAGRAM_MAX_HASHTAGS = 5

#: A hashtag as Instagram links one: ``#`` then word characters with at least one
#: letter, not inside a word, an HTML entity (``&#39;``) or a URL fragment (``/#x``).
HASHTAG_RE = re.compile(r"(?<![\w&/#])#\w*[^\W\d_]\w*")


class InstagramHashtagCapError(ValueError):
    """An Instagram caption (with its first comment) carries more than
    :data:`INSTAGRAM_MAX_HASHTAGS` hashtags. Raised by the publish-side gates;
    nothing was sent."""


def instagram_hashtags_in(*texts: Optional[str]) -> list[str]:
    """Every hashtag in ``texts``, in order, each occurrence counted (a repeat
    is a second hashtag on the post). A value that is not a string is read as
    ``str()`` reads it, as the CSV writer would write it."""
    found: list[str] = []
    for text in texts:
        if text:
            found.extend(HASHTAG_RE.findall(text if isinstance(text, str) else str(text)))
    return found


def count_instagram_hashtags(*texts: Optional[str]) -> int:
    """How many hashtags ``texts`` carry together (see :func:`instagram_hashtags_in`)."""
    return len(instagram_hashtags_in(*texts))


def _keep_set(tags: Sequence[str], keep_first: Iterable[str], limit: int) -> set[str]:
    """The lowercased tags kept: ``keep_first`` (in its order) first, then the rest
    in ``tags`` order, case-insensitively unique, at most ``limit``."""
    present = {t.lower() for t in tags}
    kept: list[str] = []
    for tag in [*keep_first, *tags]:
        low = tag.lower()
        if low in present and low not in kept:
            kept.append(low)
        if len(kept) >= limit:
            break
    return set(kept)


def cap_instagram_hashtags(
    tags: Sequence[str],
    *,
    keep_first: Iterable[str] = (),
    limit: int = INSTAGRAM_MAX_HASHTAGS,
) -> list[str]:
    """``tags`` cut to at most ``limit`` (default :data:`INSTAGRAM_MAX_HASHTAGS`),
    case-insensitively unique, in their own order.

    Which tags survive: the ones in ``keep_first`` first, in that order (the most
    specific -- the place and region tags), then the others in ``tags`` order. A
    ``keep_first`` tag absent from ``tags`` is ignored. ``limit`` above the cap is
    refused: a caller may ask for fewer, never more."""
    if limit > INSTAGRAM_MAX_HASHTAGS:
        raise ValueError(
            f"Instagram takes at most {INSTAGRAM_MAX_HASHTAGS} hashtags; limit={limit} refused"
        )
    if limit <= 0:
        return []
    keep = _keep_set(list(tags), keep_first, limit)
    out: list[str] = []
    for tag in tags:
        low = tag.lower()
        if low in keep and low not in {t.lower() for t in out}:
            out.append(tag)
    return out


def trim_instagram_caption(
    caption: str,
    *,
    keep_first: Iterable[str] = (),
    limit: int = INSTAGRAM_MAX_HASHTAGS,
) -> str:
    """``caption`` with its hashtags cut to the cap (:func:`cap_instagram_hashtags`
    picks which stay; a repeat of a kept tag goes too). Text is untouched apart
    from the dropped tags: spaces they leave collapse, and a line they emptied is
    removed. Unchanged when already within the cap."""
    found = instagram_hashtags_in(caption)
    unique = {t.lower() for t in found}
    if len(found) <= limit and len(unique) == len(found) and limit <= INSTAGRAM_MAX_HASHTAGS:
        return caption
    keep = {t.lower() for t in cap_instagram_hashtags(found, keep_first=keep_first, limit=limit)}
    used: set[str] = set()

    def swap(match: "re.Match[str]") -> str:
        low = match.group().lower()
        if low in keep and low not in used:
            used.add(low)
            return match.group()
        return ""

    lines = []
    for line in caption.split("\n"):
        new = HASHTAG_RE.sub(swap, line)
        if new == line:
            lines.append(line)
            continue
        new = re.sub(r"[ \t]{2,}", " ", new).strip()
        if new:
            lines.append(new)
        elif lines and lines[-1].strip() == "":
            continue  # the tags' line is gone; don't leave a doubled gap
        else:
            lines.append("")
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def assert_instagram_hashtags_within_cap(
    caption: Optional[str], first_comment: Optional[str] = None, *, where: str = ""
) -> None:
    """Refuse an Instagram post whose caption plus first comment carry more than
    :data:`INSTAGRAM_MAX_HASHTAGS` hashtags. The publish-side gate: it never trims
    (a builder should have, with :func:`trim_instagram_caption`)."""
    in_caption = instagram_hashtags_in(caption)
    in_comment = instagram_hashtags_in(first_comment)
    total = len(in_caption) + len(in_comment)
    if total > INSTAGRAM_MAX_HASHTAGS:
        place = f"{where}: " if where else ""
        detail = f"{len(in_caption)} in the caption"
        if in_comment:
            detail += f" + {len(in_comment)} in the first comment"
        raise InstagramHashtagCapError(
            f"{place}Instagram post carries {total} hashtags ({detail}); Instagram takes at "
            f"most {INSTAGRAM_MAX_HASHTAGS}. Nothing was sent: rebuild the caption "
            f"(trim_instagram_caption) instead of publishing it."
        )
