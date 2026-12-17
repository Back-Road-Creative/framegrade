"""What a Short's generated title may say that the final-text review can back.

Waypost's review refuses every word of a title that no cited evidence backs and
that is not filler. A Short's title is not free prose: ``social_generator`` makes
it from a stamp ("Feb 24, 2nd stretch"), one of a few bodies and closing
hashtags. This module backs those template words from the record itself, so the
generator's own output is reviewable and nothing else is:

* the stamp only when it is exactly the stamp ``recording_date`` produces;
* a weekday only when it is ``recording_date``'s weekday;
* "seconds" only in the generator's two second-bearing bodies;
* the words of the generator's own lead ("Driving through", or a classified
  terrain's "Coastal roads,") only where they open the place line, so a Short's
  title says what it shows and never the place alone (owner, 2026-12-06);
* a hashtag only when it is one of the generator's own tag lists, or a name of
  the clip's own region votes (the same rule the Short's tags follow).

Any other word stays an unbacked name and the Short is refused. The backed words
travel as the review's ``text_policy`` (``short_text_policy``), which is also what
``check_final_text`` verifies against, so there is no bypass flag and no second
policy to drift.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Iterable

from ..pipeline.final_text_record import GMS_TEXT_POLICY
from ..pipeline.social_generator import (
    _CAPTION_TERRAINS,
    DRIVE_TITLE_LEAD,
    GENERIC_HASHTAGS,
    TERRAIN_DESCRIPTORS,
    TERRAIN_HASHTAGS,
    title_stamp,
    weekday_name,
)
from ..pipeline.text_format import split_trailing_hashtags

_STAMPED = re.compile(r"(?P<stamp>[A-Z][a-z]{2} \d{1,2}, (?P<n>\d+)[a-z]{2} stretch): (?P<body>.+)")
_SECONDS_BODY = re.compile(r"(?P<secs>\d+) seconds(?:, | on a (?P<weekday>[A-Z][a-z]+)$)")
_WEEKDAY_BODY = re.compile(r".*, on a (?P<weekday>[A-Z][a-z]+)$")
_WORD = re.compile(r"[^\W_]+")


def _words(text: str) -> set:
    return {w.casefold() for w in _WORD.findall(text)}


def _squash(name: str) -> str:
    return "".join(ch for ch in name if ch.isalnum())


def _clip_hashtag_names(regions: Iterable[str]) -> set:
    """``polkcounty``, ``northcarolina``: the squashed components of each region vote."""
    names = set()
    for label in regions:
        for part in str(label).split(","):
            if part.strip():
                names.add(_squash(part).casefold())
    return names


def _allowed_tags(regions: Iterable[str]) -> set:
    allowed = {t.casefold().lstrip("#") for t in (*GENERIC_HASHTAGS,)}
    for tags in TERRAIN_HASHTAGS.values():
        allowed.update(t.casefold().lstrip("#") for t in tags)
    return allowed | _clip_hashtag_names(regions)


def title_hashtag_backed(tag: str, regions: Iterable[str]) -> bool:
    """``tag`` is a word a Short's title review backs for a clip voting ``regions``: the
    policy's own filler (``#Shorts``), a generator tag list, or a region-vote component.
    The plan builder appends only such tags to a title, so it never builds one the review
    refuses (Old Head Short #7's ``#Ireland`` for a "County Cork" vote, 2026-11-25)."""
    name = tag.lstrip("#").casefold()
    filler = {w.casefold() for w in GMS_TEXT_POLICY.filler_words}
    return name in filler or name in _allowed_tags(regions)


def _backed_stamp_match(body: str, recording_date: str):
    """The stamped-title match of ``body`` when its stamp is exactly the one
    ``recording_date`` produces, else ``None``."""
    match = _STAMPED.fullmatch(body)
    if match is None:
        return None
    try:
        return match if title_stamp(recording_date, int(match["n"])) == match["stamp"] else None
    except ValueError:
        return None


def backed_title_stamp(title: str, recording_date: str) -> str:
    """The stamp ("Mar 5, 2nd stretch") of a stamped ``title`` the record backs, else ``""``.

    The Short's description repeats it, so Shorts of one drive that name one place
    never send the same description (the reviewed line is otherwise only the place)."""
    match = _backed_stamp_match(split_trailing_hashtags(title or "")[0], recording_date)
    return match["stamp"] if match is not None else ""


def _body_detail(body: str, recording_date: str) -> tuple:
    """``(secs, weekday)`` a stamped title's ``body`` says and the record backs:
    the clip length of a second-bearing body, else ``""``; the weekday only when
    it is ``recording_date``'s, else ``""``."""
    weekday = weekday_name(recording_date)
    seconds = _SECONDS_BODY.match(body)
    if seconds is not None:
        return seconds["secs"], weekday if seconds["weekday"] == weekday else ""
    day = _WEEKDAY_BODY.fullmatch(body)
    return "", weekday if day is not None and day["weekday"] == weekday else ""


def backed_title_detail(title: str, recording_date: str) -> str:
    """The stamped ``title``'s backed words besides its stamp and place ("38 seconds",
    "on a Friday", "38 seconds on a Friday"), else ``""``.

    Two drives filmed on one day each number their own Shorts, so their stamps
    match ("Sep 19, 1st stretch"); the description adds these words so it differs
    whenever the titles do (Old Head and Clonakilty, County Cork, 2026-12-03)."""
    match = _backed_stamp_match(split_trailing_hashtags(title or "")[0], recording_date)
    if match is None:
        return ""
    secs, weekday = _body_detail(match["body"], recording_date)
    parts = [f"{secs} seconds" if secs else "", f"on a {weekday}" if weekday else ""]
    return " ".join(p for p in parts if p)


def _lead_openers() -> tuple:
    """The generator's place-line openers: ``DRIVE_TITLE_LEAD`` up to its place, and
    each caption terrain's ``"<Descriptor>, "`` (``reel_title.feature_lead``)."""
    drive = DRIVE_TITLE_LEAD.split("{location}")[0]
    terrains = (f"{TERRAIN_DESCRIPTORS[t].capitalize()}, " for t in _CAPTION_TERRAINS)
    return (drive, *terrains)


def _backed_lead(body: str) -> set:
    """The words of the generator's lead where it opens ``body``'s place line (at its
    start, or after a stamped body's ``"N seconds, "``), else nothing."""
    for opener in _lead_openers():
        if re.search(r"(?:^|, )" + re.escape(opener) + r"(?=\w)", body):
            return _words(opener)
    return set()


def short_title_filler(title: str, recording_date: str, regions: Iterable[str]) -> tuple:
    """Words of ``title`` that the record backs and so are not names to cite."""
    body, hashtags = split_trailing_hashtags(title or "")
    backed: set = set()
    allowed_tags = _allowed_tags(regions)
    for tag in hashtags.split():
        name = tag.lstrip("#").casefold()
        if name in allowed_tags:
            backed.add(name)
    match = _backed_stamp_match(body, recording_date)
    backed |= _backed_lead(match["body"] if match is not None else body)
    if match is None:
        return tuple(sorted(backed))
    backed |= _words(match["stamp"])
    secs, weekday = _body_detail(match["body"], recording_date)
    if secs:
        backed.add("seconds")
    if weekday:
        backed |= {"on", "a", weekday.casefold()}
    return tuple(sorted(backed))


def short_text_policy(record):
    """GMS's policy with the words ``record``'s own title has the record to back."""
    extra = short_title_filler(
        record.payloads.youtube.title, record.recording_date, record.sampled_regions
    )
    return replace(GMS_TEXT_POLICY, filler_words=(*GMS_TEXT_POLICY.filler_words, *extra))
