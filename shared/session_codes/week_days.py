"""Weekday labels and day groups of week lines ('Wed/Thu', 'Mon,Wed', 'Mon-Wed'), shared by the plan builder's
week strings and the workout creator's compact week lines (pure code)."""

import re
from typing import Optional

DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DAY_KEYS = {d.lower(): d for d in DAYS} | {
    "monday": "Mon", "tuesday": "Tue", "wednesday": "Wed", "thursday": "Thu", "friday": "Fri",
    "saturday": "Sat", "sunday": "Sun", "tu": "Tue", "tues": "Tue", "weds": "Wed",
    "th": "Thu", "thur": "Thu", "thurs": "Thu",
}
_GROUP_SPLIT_RE = re.compile(r"\s*[/,&]\s*")


def day_label(token: object) -> Optional[str]:
    """'Mon' for 'mon' / 'Monday' (None when not a weekday)."""
    return DAY_KEYS.get(str(token or "").strip().lower())


def day_group(text: object) -> Optional[list[str]]:
    """Weekday labels of a day group in week order: 'Wed/Thu', 'Mon,Wed', 'Mon-Wed', 'Tuesday & Thursday'.
    None when any part is not a weekday (e.g. a phase or focus segment)."""
    labels: list[str] = []
    for part in _GROUP_SPLIT_RE.split(str(text or "").strip()):
        first, sep, last = part.partition("-")
        a, b = day_label(first), day_label(last) if sep else None
        if a is None or (sep and (b is None or DAYS.index(b) < DAYS.index(a))):
            return None
        labels.extend(DAYS[DAYS.index(a): DAYS.index(b or a) + 1])
    return sorted(set(labels), key=DAYS.index)
