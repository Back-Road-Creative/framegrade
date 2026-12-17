"""How a day is named to people: by its date (owner, 2026-12-08: "we are no longer
putting day 1, day 2, etc. on there ... it will merely list the date").

The day NUMBER stays the internal key (``--day N``, ``<trip>-<N>`` ids, ``#day-N``
links, folder names); only text a person reads uses this label."""

from __future__ import annotations

import re
from datetime import date, datetime

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def day_date_label(value: date | datetime | str | None) -> str:
    """``Mon 7 Dec 2026`` from a date, a datetime or ``YYYY-MM-DD``; ``""`` for none
    (or text that is not a date), so a caller leaves the date out rather than guess."""
    if not value:
        return ""
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value.strip()[:10])
        except ValueError:
            return ""
    weekday = value.isocalendar()[2]  # 1 = Mon; display only, never a slot decision
    return f"{_WEEKDAYS[weekday - 1]} {value.day} {_MONTHS[value.month - 1]} {value.year}"


# "Day 12: ", "day 3 - ", "Days 4-5: " or a bare "Day 21" at the start; "Daybreak" and
# "Day trip" are words, not a day number, and stay.
_DAY_NUMBER_OPENER = re.compile(
    r"^\s*days?\s+\d{1,3}(?:\s*[-–]\s*\d{1,3})?(?:\s*[:\-–—.,]\s*|\s*$)",
    re.IGNORECASE,
)


def without_day_number(text: str) -> str:
    """The text without a leading day number (notes often open "Day 12: Kilcrohane");
    a day is shown by its date, so the number never reaches a heading."""
    return _DAY_NUMBER_OPENER.sub("", text or "", count=1).strip()
