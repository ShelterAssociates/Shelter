"""Days as AVNI stores them.

The phone app stores a day as the UTC instant of India midnight
(`2026-12-15T18:30:00.000Z` is 16 December); the console writes a bare
`2026-12-16`. Everything on the desk compares and shows India days, so both
forms are the same day.
"""

import re
from datetime import date, datetime, timedelta, timezone

from dateutil import parser

IST = timezone(timedelta(hours=5, minutes=30))


def to_day(value):
    """The India calendar day of a stored value, or None when there is none."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(IST).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        if len(text) == 10:
            return datetime.strptime(text, "%Y-%m-%d").date()
        moment = parser.isoparse(text)
    except (ValueError, OverflowError):
        return None
    return moment.astimezone(IST).date() if moment.tzinfo else moment.date()


YEAR_FIRST = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
DAY_FIRST = re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$")


def strict_day(value):
    """A day somebody typed or pasted: YYYY-MM-DD or DD-MM-YYYY and nothing else, or None.

    Deliberately narrow. A looser reader turns "5", an Excel serial or "tomorrow" into some date, and a
    quantity pasted into a date column would then be saved as one.
    """
    if isinstance(value, datetime):
        return to_day(value)
    if isinstance(value, date):
        return value
    text = str(value).strip() if isinstance(value, str) else ""
    match = YEAR_FIRST.match(text)
    parts = (match.group(1), match.group(2), match.group(3)) if match else None
    if parts is None:
        match = DAY_FIRST.match(text)
        parts = (match.group(3), match.group(2), match.group(1)) if match else None
    if parts is None:
        return None
    try:
        return date(int(parts[0]), int(parts[1]), int(parts[2]))
    except ValueError:
        return None


def same_day(first, second):
    return to_day(first) == to_day(second)


def show(value):
    """DD-MM-YYYY, or an empty string."""
    day = to_day(value)
    return day.strftime("%d-%m-%Y") if day else ""


def iso(value):
    """YYYY-MM-DD, the form the desk writes, or None."""
    day = to_day(value)
    return day.isoformat() if day else None


def today():
    return datetime.now(IST).date()
