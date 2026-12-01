"""Hold a queued post whose place label names only a country, before it uploads.

The render-time gates (``content_gates.bare_country_problem`` in the location
invariants and the pre-encode gate, ``bracket_route.common_region``) stop a new
Short from being labelled just "Ireland". Rows queued before those gates existed
still carry the old text, and nothing re-read it before the upload: seven
Clonakilty Shorts sat in the queue titled "Sep 19, 1st stretch: 38 seconds,
Ireland" (2026-12-01).

:func:`place_label_problem` applies the same rule to a queued record, from the
record alone (no network, no GPS): its title's place, the stamped title's body
place, its sampled regions and its bracket label. The drain holds a row this
names (``dispatch.drain_queue(place_label_problem=...)``): no lease, no
transition, no attempt charged, one incident, on every platform. The row
publishes once its text is fixed (a re-render, ``queue sync-short-text``) or the
operator cancels it.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Iterable, Mapping, Optional, Tuple

from .models import PublishRecord

logger = logging.getLogger(__name__)

#: Incident kind the drain writes for a held row.
PLACE_LABEL_HOLD_KIND = "delivery_place_label_hold"

_WEEKDAYS = "monday|tuesday|wednesday|thursday|friday|saturday|sunday"
#: A stamped title's body (``social_generator.STAMPED_BODY_TEMPLATES``), stamp off,
#: lowercased words: "{location}", "{location} on a {weekday}", "{secs} seconds {location}".
_STAMPED_BODY_RE = re.compile(rf"^(?:\d+ seconds )?(?P<place>.+?)(?: on a (?:{_WEEKDAYS}))?$")


def _labels(record: PublishRecord) -> Iterable[Tuple[str, str, str]]:
    """``(where, place, shown)`` for every place label the record would publish:
    the place to judge, and the text to name in the hold."""
    from .anti_spam_gate import title_body, title_place

    youtube = record.payloads.youtube
    if youtube is not None:
        place = title_place(record)
        if place:
            yield "title", place, youtube.title
        body = title_body(record)
        match = _STAMPED_BODY_RE.match(body) if body else None
        if match and not re.fullmatch(r"\d+ seconds(?: on a .+)?", body):
            yield "title", match.group("place"), youtube.title
    for region in record.sampled_regions:
        yield "place label", region, region
    label = (record.bracket_route or {}).get("label")
    if label:
        yield "bracket label", str(label), str(label)


def place_label_problem(record: PublishRecord) -> Optional[str]:
    """Why this record's place label may not publish, ``None`` when it may.

    A label that names only a country ("Ireland", "Ireland in 4K") is refused
    wherever it appears: viewers can't check it against the footage."""
    from ..pipeline.validation.content_gates import bare_country_problem

    for where, place, shown in _labels(record):
        if bare_country_problem(place):
            return (
                f"{where} {shown!r} names only a country, not a place a viewer can check; "
                "re-render the Short or rewrite its text (queue sync-short-text), or cancel it"
            )
    return None


def row_place_label_check(
    load_record: Callable[[str, int], PublishRecord],
) -> Callable[[Mapping[str, Any]], Optional[str]]:
    """``row -> problem`` for ``drain_queue``, reading each row's record with
    ``load_record(project_name, short_index)`` (the drain's own record loader).

    A record that can't be read is not judged here (``None``): the handler reads the
    same record and already records that failure its own way."""

    def check(row: Mapping[str, Any]) -> Optional[str]:
        try:
            record = load_record(row["project_name"], row["short_index"])
        except Exception as exc:  # noqa: BLE001 -- the handler reports an unreadable record
            logger.debug("place label gate: record for delivery %s unreadable: %s", row["id"], exc)
            return None
        return place_label_problem(record)

    return check
