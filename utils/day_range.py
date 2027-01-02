"""The one date filter of the staff lists: a billing cycle, a financial year, or from and to dates.

In the address `cycle` is a cycle's first day (2026-12-06), a year (fy-2026-27) or "custom" (then `from` and `to`)."""

import datetime

from django.utils import timezone

from monitoring import cycles

CUSTOM, YEAR = "custom", "fy-"
KEYS = ("cycle", "from", "to")
CYCLES_SHOWN = 24
FIRST_YEAR = 2018


def iso_day(text):
    try:
        day = cycles.parse((text or "").strip())
    except ValueError:
        return None
    return day if 2000 <= day.year <= 2100 else None


def shown(day):
    return day.strftime("%d-%m-%Y")


def year_start(day):
    return datetime.date(day.year if day.month >= 4 else day.year - 1, 4, 1)


def year_name(first):
    return "{}-{:02d}".format(first, (first + 1) % 100)


def year_range(text):
    """(1 April, 31 March) of "2026-27", or None."""
    first = text[:4]
    if not (first.isdecimal() and len(first) == 4 and FIRST_YEAR - 10 <= int(first) <= 2100 and text == year_name(int(first))):
        return None
    return datetime.date(int(first), 4, 1), datetime.date(int(first) + 1, 3, 31)


def old_address(params):
    """Links saved before this filter: month=2026-12 and fy=2026-27."""
    year = (params.get("fy") or "").strip()
    if year_range(year):
        return {"cycle": YEAR + year}
    first = iso_day((params.get("month") or "").strip() + "-01")
    if first is None:
        return {}
    return {"cycle": CUSTOM, "from": first.isoformat(), "to": (cycles.first_of_next_month(first) - cycles.ONE_DAY).isoformat()}


def read(params, default=""):
    """{cycle, from, to, since, until, start, end, dates}: `since`/`until` are days or None, `start`/`end` the same as
    ISO text or "", `dates` the words for a heading or a file. An address that cannot be read filters nothing."""
    given = params if (params.get("cycle") or "").strip() else old_address(params) or (
        {"cycle": default} if "cycle" not in params else {})
    cycle = (given.get("cycle") or "").strip()[:20]
    since = until = None
    words = ""
    if cycle == CUSTOM:
        since, until = iso_day(given.get("from")), iso_day(given.get("to"))
        if since and until and since > until:
            since, until = until, since
        words = " ".join(word + shown(day) for word, day in (("from ", since), ("to ", until)) if day)
    elif cycle.startswith(YEAR) and year_range(cycle[len(YEAR):]):
        since, until = year_range(cycle[len(YEAR):])
        words = "financial year " + cycle[len(YEAR):]
    else:
        first = iso_day(cycle)
        if first is not None and cycles.cycle_of(first).start == first:
            since, until = cycles.cycle_of(first)
            words = cycles.label(cycles.cycle_of(first))
        else:
            cycle = ""
    start, end = (day.isoformat() if day else "" for day in (since, until))
    return {"cycle": cycle, "from": start if cycle == CUSTOM else "", "to": end if cycle == CUSTOM else "",
            "since": since, "until": until, "start": start, "end": end, "dates": words}


def options(chosen=None, floor=None, today=None):
    """[(heading, [(value, words)])] for the select: cycles newest first (from `floor`, else the last year), then years."""
    today = today or timezone.localdate()
    found = cycles.cycles_from(floor or today - datetime.timedelta(days=365), today)[:CYCLES_SHOWN]
    first = year_start(today).year
    last = max(year_start(floor).year, FIRST_YEAR) if floor else FIRST_YEAR
    in_cycles = [(cycle.start.isoformat(), cycles.label(cycle)) for cycle in found]
    in_years = [(YEAR + year_name(year), year_name(year)) for year in range(first, last - 1, -1)]
    value = (chosen or {}).get("cycle", "")
    if value and value != CUSTOM and value not in dict(in_cycles + in_years):
        (in_years if value.startswith(YEAR) else in_cycles).append(
            (value, value[len(YEAR):] if value.startswith(YEAR) else chosen["dates"]))
    return [("Billing cycle", in_cycles), ("Financial year", in_years)]


def context(params, floor=None, default=""):
    """What partials/day_range.html needs, for a page's context."""
    chosen = read(params, default)
    return {"day_range": chosen, "day_range_options": options(chosen, floor)}


def ranges(choices):
    """{value: [first day, last day]} of `options`, ISO text, for a list its own page narrows."""
    found = ((value, read({"cycle": value})) for heading, pairs in choices for value, words in pairs)
    return {value: [chosen["start"], chosen["end"]] for value, chosen in found}


def narrow(rows, field, chosen):
    """A queryset narrowed by a date field."""
    if chosen["since"]:
        rows = rows.filter(**{field + "__gte": chosen["since"]})
    if chosen["until"]:
        rows = rows.filter(**{field + "__lte": chosen["until"]})
    return rows


def holds(chosen, day):
    """A day (or moment) inside the range; no day is only inside when nothing is chosen."""
    if not chosen["since"] and not chosen["until"]:
        return True
    if isinstance(day, datetime.datetime):
        day = cycles.ist_day(day)
    return bool(day) and (not chosen["since"] or day >= chosen["since"]) and (not chosen["until"] or day <= chosen["until"])


def query(chosen):
    """The filter as address parts, to keep it in links."""
    return {key: chosen[key] for key in KEYS if chosen[key]}
