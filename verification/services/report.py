"""The audit workbook of one city: every household, paper, decision, gap and donor allocation."""

import io

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Font

from mastersheet.sheet.challans import PHASE_NAMES
from verification.models import (
    EVENT_NAMES, EXCEPTION_NAMES, KIND_NAMES, PASSES, STATUS_NAMES, Clearance, Event, Gap, Item,
)
from verification.services import readiness
from verification.services.gaps import IN_DAILY, SHOWN_NAMES, shown_kinds
from verification.services.present import person, shown_day, shown_moment

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def safe(values):
    """Text that starts like a formula is kept as text."""
    return ["'" + value if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r", "\n") else value for value in values]


def sheet(book, title, header, rows, widths):
    page = book.create_sheet(title)
    page.append(header)
    for cell in page[1]:
        cell.font = Font(bold=True)
    for row in rows:
        page.append(safe(row))
    page.freeze_panes = "A2"
    for index, width in enumerate(widths):
        page.column_dimensions[chr(65 + index)].width = width
    return page


def last_pass(events):
    """(who, when, how) of the last decision that passed each level, as text."""
    passed = [event for event in events if event.kind in PASSES]
    return "; ".join("{}: {} {}{}".format(event.step_name, person(event.user), shown_moment(event.created_on),
                                          " (exception)" if event.kind == "verified_exception" else "") for event in passed)


def workbook(city):
    book = Workbook()
    book.remove(book.active)
    items = list(Item.objects.filter(city=city).select_related("slum").order_by("slum__name", "household_number", "kind", "id"))
    events = {}
    for event in Event.objects.filter(item__city=city).select_related("user").order_by("id"):
        events.setdefault(event.item_id, []).append(event)

    rows = []
    for slum_id, slum_name in sorted({(item.slum_id, item.slum.name) for item in items}, key=lambda pair: pair[1]):
        for entry in readiness.households(slum_id).values():
            states = {line["key"]: readiness.STATE_NAMES.get(line["state"], line["state"]) for line in entry["lines"]}
            rows.append([slum_name, entry["number"], "Yes" if entry["ready"] else "No", "Yes" if entry["exception"] else "",
                         states.get("agreement", ""), states.get("p1", ""), states.get("p2", ""), states.get("p3", ""),
                         states.get("st", ""), states.get("factsheet", ""), "; ".join(readiness.missing_of(entry))])
    sheet(book, "Households", ["Slum", "House", "Ready for a donor", "With an exception", "Agreement", "Phase 1", "Phase 2",
                               "Door", "Septic tank", "Factsheet", "What is missing"], rows, (30, 8, 10, 10, 14, 14, 14, 14, 14, 14, 60))

    rows = []
    for item in items:
        own = events.get(item.pk, [])
        rows.append([KIND_NAMES[item.kind], item.label, item.slum.name, item.household_number, PHASE_NAMES.get(item.phase, ""),
                     STATUS_NAMES[item.status], "Yes" if item.exception else "", item.uploaded_by, shown_moment(item.uploaded_on),
                     shown_moment(item.first_seen), last_pass(own), "; ".join(finding["text"] for finding in item.findings),
                     item.reminder_count or "", item.record_uuid])
    sheet(book, "Papers", ["What", "Paper", "Slum", "House", "Phase", "State", "Exception", "Uploaded by", "Uploaded on",
                           "Arrived", "Passed by", "What the system found", "Reminders", "AVNI id"],
          rows, (20, 30, 28, 8, 14, 16, 10, 22, 16, 16, 50, 50, 10, 38))

    rows = [[shown_moment(event.created_on), EVENT_NAMES.get(event.kind, event.kind), item.label, item.slum.name,
             item.household_number, event.step_name, person(event.user), EXCEPTION_NAMES.get(event.category, ""), event.comment]
            for item in items for event in events.get(item.pk, []) if event.kind != "arrived"]
    sheet(book, "History", ["When", "What happened", "Paper", "Slum", "House", "Level", "Who", "Exception reason", "Comment"],
          rows, (16, 22, 30, 28, 8, 16, 22, 26, 60))

    city_gaps = list(Gap.objects.filter(city=city).select_related("slum", "excepted_by").order_by("closed_on", "slum__name", "household_number"))
    shown = shown_kinds(city_gaps)
    rows = [[SHOWN_NAMES[shown[gap.pk]], gap.slum.name, gap.household_number, PHASE_NAMES.get(gap.phase, ""),
             shown_day(gap.detail.get("given") or gap.detail.get("challan_day") or gap.detail.get("completed")),
             shown_moment(gap.first_seen), "Came in the old form" if shown[gap.pk] == IN_DAILY else "Open" if gap.closed_on is None else "Exception" if gap.closed_as == "excepted" else "Corrected",
             shown_moment(gap.closed_on), person(gap.excepted_by) if gap.excepted_by_id else "",
             EXCEPTION_NAMES.get(gap.exception_category, ""), gap.exception_reason, gap.reminder_count or ""]
            for gap in city_gaps]
    sheet(book, "Missing", ["What", "Slum", "House", "Phase", "Date", "Since", "State", "Closed", "Accepted by", "Why",
                            "Reason", "Reminders"], rows, (34, 28, 8, 14, 12, 16, 12, 16, 22, 24, 50, 10))

    rows = [[shown_moment(line.created_on), line.slum.name, line.household_number, str(line.sponsor_project), person(line.user),
             line.get_rule_display(), "Outside the rule" if line.ready is None else "Yes" if line.ready else "No", "; ".join(line.missing)]
            for line in Clearance.objects.filter(slum__electoral_ward__administrative_ward__city=city).select_related(
                "slum", "sponsor_project", "user")]
    sheet(book, "Donor allocations", ["When", "Slum", "House", "Project", "By", "Rule", "Ready", "What was missing"],
          rows, (16, 28, 8, 30, 22, 10, 16, 60))

    content = io.BytesIO()
    book.save(content)
    name = "verification-{}-{}.xlsx".format(str(city).lower().replace(" ", "-"), timezone.localdate().isoformat())
    return name, content.getvalue()
