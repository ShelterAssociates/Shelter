"""The donor card's history: every change to a card and every step taken with it, one line each.

A line is written in the same transaction as the change it is about, so a number cannot change without one.
Lines are never changed or deleted (reports.models.DonorCardEvent). Only staff see them.
"""

from contextlib import contextmanager
from datetime import timedelta
from functools import wraps

from django.db.models import Q
from django.utils import timezone

from reports.models import DonorCardEvent

TEXT_LIMIT = 2000
JOIN_WITHIN = timedelta(minutes=10)
JOINED_KINDS = ("number", "remarks", "caption", "layout")
ENDS_A_LINE = ("finish", "copy", "status")
SHOWN_ROWS = 200
MOST_ROWS = 5000
# What a person leaves behind who empties a box again: the box waits for a number, from the records or from someone.
EMPTIED = "Missing"
KIND_NAMES = dict(DonorCardEvent.KINDS)
SOURCE_NAMES = dict(DonorCardEvent.SOURCES)


def as_text(value):
    return "" if value is None else str(value).replace("\x00", "")[:TEXT_LIMIT]


def build(project_report, kind, user=None, month=None, **details):
    """One unsaved history line; details are DonorCardEvent fields."""
    for name in ("before", "after"):
        details[name] = as_text(details.get(name))
    for name, limit in (("label", 500), ("field", 60), ("reason", 255)):
        details[name] = as_text(details.get(name))[:limit]
    return DonorCardEvent(
        project_report=project_report, monthly_report=month, kind=kind, user=user,
        who=user.get_username()[:150] if user is not None
        else "Nightly job" if details.get("source") in ("records", "earlier") else "",
        **details)


def log(project_report, kind, user=None, month=None, **details):
    """Writes one history line."""
    event = build(project_report, kind, user, month, **details)
    event.save()
    return event


def log_month(monthly_report, kind, user=None, **details):
    return log(monthly_report.project_report, kind, user, monthly_report, **details)


def save_all(events):
    DonorCardEvent.objects.bulk_create(events)


@contextmanager
def reading(monthly_report):
    """Inside it, what the functions marked `once` read of this month is read once. Only for code that writes no
    numbers: an answer is built from one reading, after everything is saved."""
    if getattr(monthly_report, "_read", None) is not None:
        yield
        return
    monthly_report._read = {}
    try:
        yield
    finally:
        monthly_report._read = None


def once(read):
    @wraps(read)
    def answer(monthly_report):
        kept = getattr(monthly_report, "_read", None)
        if kept is None:
            return read(monthly_report)
        if read.__name__ not in kept:
            kept[read.__name__] = read(monthly_report)
        return kept[read.__name__]
    return answer


@once
def last_number_events(monthly_report):
    """{field: the newest history line of that number}."""
    return {event.field: event for event in DonorCardEvent.objects.filter(
        monthly_report=monthly_report, kind="number").order_by("field", "-id").distinct("field")}


def when(moment):
    return timezone.localtime(moment).strftime("%d %b %Y, %H:%M")


def changed_by(monthly_report):
    """{field: "vs, 22 Dec 2026, 14:05"}: who last changed each number of the month."""
    return {field: ("%s, %s" % (event.who or "Not known", when(event.at)))
            for field, event in last_number_events(monthly_report).items()}


def joined(events):
    """Newest first, with one person's changes to one box within JOIN_WITHIN of each other as a single line.

    A change by anyone else to that box, or a finished or copied version, ends the line: what stood in between was real.
    """
    rows, open_rows = [], {}
    for event in events:
        if event.kind in ENDS_A_LINE:
            open_rows = {}
        box = (event.kind, event.field)
        by = (event.user_id, event.source, event.reason)
        row = open_rows.get(box) if event.kind in JOINED_KINDS and event.field else None
        if row is not None and row["by"] == by and row["oldest"] - event.at <= JOIN_WITHIN:
            row["before"] = event.before
            row["oldest"] = event.at
            continue
        row = {"event": event, "before": event.before, "after": event.after, "oldest": event.at, "by": by}
        rows.append(row)
        open_rows[box] = row
    return [row for row in rows if row["event"].kind not in JOINED_KINDS or not row["event"].field
            or row["before"] != row["after"]]


def history(monthly_report, numbers_only=False, most=SHOWN_ROWS):
    """(the newest `most` lines of the editor's History box, whether there are older ones): this month's lines and the
    project's settings, newest first. Readings of the records have their own box."""
    events = DonorCardEvent.objects.filter(
        Q(monthly_report=monthly_report)
        | Q(monthly_report=None, project_report=monthly_report.project_report_id)
        | Q(monthly_report=None, project_report=None)).exclude(kind="reading")
    if numbers_only:
        events = events.filter(kind__in=("number",) + ENDS_A_LINE)
    most = max(1, min(most, MOST_ROWS))
    lines = [row for row in joined(events.order_by("-id")[:most * 5 + 1])
             if not numbers_only or row["event"].kind == "number"]
    return [
        {
            "when": when(row["event"].at),
            "who": row["event"].who,
            "kind": KIND_NAMES.get(row["event"].kind, row["event"].kind),
            "source": SOURCE_NAMES.get(row["event"].source, "") if row["event"].source != "editor" else "",
            "label": row["event"].label,
            "before": row["before"],
            "after": row["after"],
            "reason": row["event"].reason,
            "version": row["event"].version,
        }
        for row in lines[:most]
    ], len(lines) > most
