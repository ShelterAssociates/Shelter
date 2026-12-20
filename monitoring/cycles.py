"""Billing cycles and the days their monitoring mails go: pure functions, no database.

Cycle 1 is the 6th to the 20th, cycle 2 the 21st to the 5th of the next month. Material given up to the last day may
still be typed on the closing day (the 21st or the 6th) and the days after it, so the mails go on working days."""

from collections import namedtuple
from datetime import datetime, timedelta

from django.utils import timezone

Cycle = namedtuple("Cycle", "start end")
ONE_DAY = timedelta(days=1)


def parse(text):
    return datetime.strptime(text, "%Y-%m-%d").date()


def ist_day(moment):
    """Local (IST) day of a stored moment."""
    if moment is None:
        return None
    return timezone.localtime(moment).date() if timezone.is_aware(moment) else moment.date()


def first_of_next_month(day):
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)


def cycle_of(day):
    if 6 <= day.day <= 20:
        return Cycle(day.replace(day=6), day.replace(day=20))
    if day.day >= 21:
        return Cycle(day.replace(day=21), first_of_next_month(day).replace(day=5))
    return Cycle((day.replace(day=1) - ONE_DAY).replace(day=21), day.replace(day=5))


def cycle_after(cycle):
    return cycle_of(cycle.end + ONE_DAY)


def cycle_before(cycle):
    return cycle_of(cycle.start - ONE_DAY)


def closing_day(cycle):
    """The 21st or the 6th: the first day after the last day a phase may be dated in the cycle."""
    return cycle.end + ONE_DAY


def is_working(day, holidays):
    return day.weekday() < 5 and day not in holidays


def next_working(day, holidays):
    """The first working day strictly after `day`."""
    day += ONE_DAY
    while not is_working(day, holidays):
        day += ONE_DAY
    return day


def mail_days(cycle, holidays):
    """(first, second, update): the first working day after the closing day, the next, and the one after."""
    first = next_working(closing_day(cycle), holidays)
    second = next_working(first, holidays)
    return first, second, next_working(second, holidays)


def review_cycle(today, floor=None):
    """The latest cycle whose last day has passed; the running one when that is older than the floor."""
    running = cycle_of(today)
    if running.end <= today:
        return running
    before = cycle_before(running)
    if floor is not None and before.end < floor:
        return running
    return before


def cycles_from(floor, today):
    """Every cycle from the one holding `floor` to the running one, newest first."""
    found, cycle = [], cycle_of(floor)
    while cycle.start <= today:
        found.append(cycle)
        cycle = cycle_after(cycle)
    return found[::-1]


def label(cycle):
    start, end = cycle.start, cycle.end
    if start.year != end.year:
        return "{} {} {}-{} {} {}".format(start.day, start.strftime("%b"), start.year, end.day, end.strftime("%b"), end.year)
    if start.month != end.month:
        return "{} {}-{} {} {}".format(start.day, start.strftime("%b"), end.day, end.strftime("%b"), end.year)
    return "{}-{} {} {}".format(start.day, end.day, end.strftime("%b"), end.year)


def short(day):
    return "{} {}".format(day.day, day.strftime("%b"))


def filed_late(given, filed, holidays):
    """True when an entry was filed after the first mail day of the cycle its date belongs to."""
    return ist_day(filed) > mail_days(cycle_of(given), holidays)[0]


def counted_in(given, filed, holidays):
    """The cycle an entry counts in: its own, unless it was filed after that cycle's first mail day, then the cycle
    of the day it was filed."""
    if filed is not None and filed_late(given, filed, holidays):
        return cycle_of(ist_day(filed))
    return cycle_of(given)
