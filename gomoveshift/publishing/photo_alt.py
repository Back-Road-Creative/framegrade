"""Photo alt text for the Facebook and Instagram photo posts.

The media bridge passes ``alt_texts`` (one string per photo, in photo order, ""
where a photo has none) from the saved journal day. Meta takes it as
``alt_text_custom`` on a Facebook photo upload and ``alt_text`` on an Instagram
image container. Empty text is left out; text is cut to the site's own limit.
"""

from __future__ import annotations

MAX_ALT = 200  # the journal site's limit on photos[].alt


def alt_for(alt_texts, index: int, count: int) -> str:
    """Photo ``index``'s alt text of ``count`` photos, or "".

    Anything but a list or tuple of strings with one entry per photo gives ""
    for every photo: a description must never land on the wrong picture.
    """
    if (
        not isinstance(alt_texts, (list, tuple))
        or len(alt_texts) != count
        or not all(isinstance(a, str) for a in alt_texts)
        or not 0 <= index < count
    ):
        return ""
    return " ".join(alt_texts[index].split())[:MAX_ALT]


def snapshot_alts(snapshot: dict) -> dict:
    """Keep a request snapshot as it was before alt text: no key when none."""
    if snapshot.get("alt_texts") is None:
        snapshot.pop("alt_texts", None)
    else:
        snapshot["alt_texts"] = list(snapshot["alt_texts"])
    return snapshot
