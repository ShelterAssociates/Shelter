"""Days as AVNI stores them.

The phone app stores a day as the UTC instant of India midnight
(`2026-12-15T18:30:00.000Z` is 16 December); the console writes a bare
`2026-12-16`. Everything on the desk compares and shows India days, so both
forms are the same day.
"""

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
