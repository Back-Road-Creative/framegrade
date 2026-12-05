"""Give a YouTube Short refused or held as near-identical a distinct text, with code only.

2026-12-03: the Short of a Sunday long-form was refused at enqueue as
``near_duplicate_text_refused`` (its title said the same place as a live row) and
nothing ever looked at it again. A Short's title may name only its own measured
place, so two Shorts of one place on one channel collide; the generator's answer
for that is the STAMPED title, ``"{Mon} {D}, {N}th stretch: {body}"``, built from the
Short's own recording day and its position in that day, and the final-text review
and the reviewed description both carry the stamp.

:func:`heal` builds those stamped texts from what the plan already holds -- the
recording date, the day ordinal :func:`plan_bracket_sync.ordinal_basis` reads from the
plan itself, the media's measured length and the title's own place -- with the
generator's own body templates (``social_generator.STAMPED_BODY_TEMPLATES``), in a fixed
order. A candidate is taken only when the final-text review agrees with it
(``youtube_adapter.short_review_refusal``, the check dispatch runs), its payload is
within the platform limits, it shares no new first-3-word prefix with a live title, and
``youtube_distinct.find_near_duplicate`` -- unchanged -- finds nothing near it. No
model is called and no threshold is relaxed: when no candidate passes, the caller
refuses or holds exactly as before.

:func:`write_healed_text` replaces the Short's title (and description) in its sidecar
atomically, after the new file loads as a plan, so the adapter sends what was checked.
The plan's ``reviewed_plan_hash`` is left as it is (as ``plan_title_sync`` does), so a
queued row keeps its ``plan_hash``.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from .models import PayloadLimitError, PublishRecord, validate_payloads
from .youtube_distinct import PostText, find_near_duplicate, sent_texts

logger = logging.getLogger(__name__)

#: A title that already carries the generator's stamp: ``"Aug 20, 2nd stretch: <body>"``.
_STAMPED = re.compile(
    r"^(?P<stamp>[A-Z][a-z]{2} \d{1,2}, \d+(?:st|nd|rd|th) stretch): (?P<body>.+)$"
)


@dataclass(frozen=True)
class Healed:
    """The record with its new text, and that text as the guard compares it."""

    record: PublishRecord
    text: PostText

    @property
    def title(self) -> str:
        return self.record.payloads.youtube.title

    @property
    def description(self) -> str:
        return self.record.payloads.youtube.description


def plan_ordinal(sidecar: Path, project_name: str, short_index: int) -> Optional[int]:
    """The Short's 1-based position in its recording day, from the plan itself
    (``plan_bracket_sync.ordinal_basis``), or ``None`` when the sidecar can't say."""
    from .plan_bracket_sync import ordinal_basis

    try:
        shorts = json.loads(Path(sidecar).read_text(encoding="utf-8"))["shorts"]
        ordinals = ordinal_basis(shorts)
        for short, ordinal in zip(shorts, ordinals):
            if short["project_name"] == project_name and short["short_index"] == short_index:
                return int(ordinal)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def candidates(record: PublishRecord, ordinal: Optional[int]) -> List[Tuple[str, str]]:
    """``(title, description)`` pairs to try, in a fixed order, each built only from the
    record's own facts. Empty when the record has no YouTube payload or no stamp can be
    built (an unparsable date, no ordinal for an unstamped title)."""
    from ..pipeline.social_generator import STAMPED_BODY_TEMPLATES, title_stamp, weekday_name
    from ..pipeline.text_format import split_trailing_hashtags

    payload = record.payloads.youtube
    if payload is None:
        return []
    body, hashtags = split_trailing_hashtags(payload.title)
    stamped = _STAMPED.match(body)
    try:
        if stamped:
            stamp, place = stamped["stamp"], stamped["body"]
        elif ordinal is not None and ordinal >= 1:
            stamp, place = title_stamp(record.recording_date, ordinal), body
        else:
            return []
        weekday = weekday_name(record.recording_date)
    except ValueError:
        return []
    place = place.strip()
    if not place:
        return []
    secs = int(round(float(record.media.duration_seconds or 0)))
    titles: List[str] = []
    for template in STAMPED_BODY_TEMPLATES:
        # A slot the body already states would say it twice and add nothing.
        if "{secs}" in template and (secs < 1 or "seconds" in place.lower()):
            continue
        if "{weekday}" in template and weekday.lower() in place.lower():
            continue
        text = f"{stamp}: {template.format(location=place, secs=secs, weekday=weekday)}"
        title = f"{text} {hashtags}" if hashtags else text
        if title != payload.title and title not in titles:
            titles.append(title)
    pairs = [(title, payload.description) for title in titles]
    if not record.sampled_regions and payload.description and stamp not in payload.description:
        # A Short with no review sends its plan description as written: it takes the stamp too.
        stamped_description = f"{payload.description.rstrip()}\n\n{stamp}"
        pairs += [(title, stamped_description) for title in titles]
    return pairs


def _with_text(record: PublishRecord, title: str, description: str) -> PublishRecord:
    youtube = dataclasses.replace(record.payloads.youtube, title=title, description=description)
    return dataclasses.replace(
        record, payloads=dataclasses.replace(record.payloads, youtube=youtube)
    )


def heal(
    record: PublishRecord, ordinal: Optional[int], others: Sequence[PostText]
) -> Optional[Healed]:
    """The first candidate (:func:`candidates`) every check passes, or ``None``."""
    from .anti_spam_gate import title_prefix_key
    from .youtube_adapter import short_review_refusal

    # A stamp the title already carries is the Short's own fact: two drives filmed one day
    # both number a "1st stretch", and the title already went past the anti-spam gate.
    own = title_prefix_key(record.payloads.youtube.title) if record.payloads.youtube else None
    live_prefixes = {title_prefix_key(o.title) for o in others if o.title} - {None, own}
    for title, description in candidates(record, ordinal):
        candidate = _with_text(record, title, description)
        try:
            validate_payloads(candidate.payloads)
        except PayloadLimitError:
            continue
        if title_prefix_key(title) in live_prefixes:
            continue
        if short_review_refusal(candidate):
            continue
        text = PostText(record.project_name, record.short_index, *sent_texts(candidate))
        if find_near_duplicate(text, others) is None:
            return Healed(candidate, text)
    return None


def write_healed_text(sidecar: Path, healed: Healed) -> None:
    """Replace the Short's YouTube title and description in ``sidecar`` (and its
    ``generator_title`` when that named the old title, since code wrote the new one).
    The new file must load as a plan before it replaces the old one."""
    from .plan_io import load_publish_plan

    sidecar = Path(sidecar)
    raw = json.loads(sidecar.read_text(encoding="utf-8"))
    record = healed.record
    for short in raw["shorts"]:
        if (
            short["project_name"] == record.project_name
            and short["short_index"] == record.short_index
        ):
            youtube = short["payloads"]["youtube"]
            if short.get("generator_title") and short["generator_title"] == youtube.get("title"):
                short["generator_title"] = healed.title
            youtube["title"] = healed.title
            youtube["description"] = healed.description
            break
    else:
        raise ValueError(f"{sidecar}: no short {record.project_name}#{record.short_index}")
    tmp = sidecar.with_name(sidecar.name + ".heal-tmp")
    tmp.write_text(json.dumps(raw, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    try:
        load_publish_plan(tmp)
    except Exception:
        tmp.unlink()
        raise
    os.replace(tmp, sidecar)
    logger.warning(
        "youtube-heal: %s #%s retitled %r",
        record.project_name,
        record.short_index,
        healed.title,
    )


def heal_row(
    conn, delivery_id: int, sidecar: str, others: Sequence[PostText]
) -> Optional[PostText]:
    """Heal the queue row ``delivery_id`` against ``others``: its sidecar takes the healed
    text and the row its new ``content_title_key``. The healed text, or ``None``."""
    from .enqueue_from_plan import content_title_key
    from .plan_io import load_publish_plan

    row = conn.execute(
        "SELECT project_name, short_index, status FROM deliveries WHERE id=?", (delivery_id,)
    ).fetchone()
    if row is None or not sidecar:
        return None
    try:
        record = next(
            r
            for r in load_publish_plan(sidecar).shorts
            if (r.project_name, r.short_index) == (row["project_name"], row["short_index"])
        )
    except (OSError, ValueError, StopIteration):
        return None
    if record.payloads.youtube is None:
        return None
    healed = heal(record, plan_ordinal(Path(sidecar), *record_key(record)), others)
    if healed is None:
        return None
    write_healed_text(Path(sidecar), healed)
    with conn:
        conn.execute(
            "UPDATE deliveries SET content_title_key=? WHERE id=?",
            (content_title_key(healed.title), delivery_id),
        )
    return dataclasses.replace(
        healed.text, delivery_id=delivery_id, status=row["status"], sidecar_path=sidecar
    )


def record_key(record: PublishRecord) -> Tuple[str, int]:
    return record.project_name, record.short_index


def release_if_distinct(conn, delivery_id: int) -> Tuple[str, str]:
    """A row held as near-identical, judged again: released to ``queued`` when nothing
    live is near it now (``"released"``) or once healed (``"healed"``); else left held
    (``"still_refused"``, the reason)."""
    from . import youtube_distinct as yd
    from .queue import STATUS_NEEDS_OPERATOR, transition

    row = conn.execute("SELECT * FROM deliveries WHERE id=?", (delivery_id,)).fetchone()
    if row is None or row["status"] != STATUS_NEEDS_OPERATOR:
        return "skipped", "no longer held"
    others = [t for t in yd.live_texts(conn) if t.delivery_id != delivery_id]
    mine = next(
        (t for t in yd.live_texts(conn, include_held=True) if t.delivery_id == delivery_id), None
    )
    if mine is None:
        return "still_refused", "its text could not be read"
    reason = yd.find_near_duplicate(mine, others)
    outcome = "released"
    if reason:
        if heal_row(conn, delivery_id, row["sidecar_path"] or "", others) is None:
            return "still_refused", reason
        outcome = "healed"
    released = transition(
        conn,
        delivery_id,
        STATUS_NEEDS_OPERATOR,
        "queued",
        next_attempt_at=None,
        next_attempt_reason=None,
        error_class=None,
        error_detail=None,
    )
    if not released:
        return "skipped", "its state changed"
    logger.warning("youtube-heal: delivery %s %s back to queued", delivery_id, outcome)
    return outcome, ""
