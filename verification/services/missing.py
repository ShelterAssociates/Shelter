"""The rows of the Missing and to check page, and the same rows as an Excel file. The page and the file are built from
the same rows, so what is downloaded is what the filters show (every page of it)."""

import io

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from mastersheet.sheet.challans import PHASE_NAMES
from mastersheet.sheet.legacy import normalize_household_number
from verification.models import GAP_NAMES, KIND_NAMES
from verification.services import present, report
from verification.services.mail import GAP_TODO, house_order

MISSING_COLUMNS = (("Slum", 32), ("City", 14), ("House", 10), ("What is missing", 30), ("Phase", 16), ("Material given or paper date", 18),
                   ("What to do", 70), ("Missing since", 17), ("Days", 8))
CHECK_COLUMNS = (("Slum", 32), ("City", 14), ("House", 10), ("Paper", 24), ("Details", 40), ("Phase", 16), ("Where it stands", 22),
                 ("Uploaded by", 26), ("Uploaded on", 17), ("Days", 8))


def missing_households(gaps):
    """One row per household with its missing papers, by slum and house number."""
    households = {}
    for gap in gaps.order_by("slum__name", "first_seen", "id"):
        row = households.setdefault((gap.slum_id, normalize_household_number(gap.household_number)),
                                    {"slum": gap.slum, "city": gap.city, "house": gap.household_number, "gaps": [], "days": 0})
        shown = dict(present.gap(gap), todo=GAP_TODO.get(gap.kind, ("", ""))[0])
        row["gaps"].append(shown)
        row["days"] = max(row["days"], shown["days"])
    return sorted(households.values(), key=lambda row: (row["slum"].name, house_order(row["house"] or "")))


def check_rows(items):
    """One row per paper waiting for a check."""
    return [{"id": item.pk, "what": KIND_NAMES[item.kind], "label": item.label, "house": item.household_number,
             "slum": item.slum, "city": item.city, "phase": PHASE_NAMES.get(item.phase, ""),
             "status": present.SHOWN_STATUS.get(item.status, item.status), "days": (timezone.now() - item.due_since).days,
             "by": item.uploaded_by, "on": present.shown_moment(item.uploaded_on)}
            for item in items.order_by("slum__name", "due_since", "id")]


def missing_lines(households):
    for row in households:
        for gap in row["gaps"]:
            detail = gap["detail"] or {}
            day = detail.get("given") or detail.get("challan_day") or detail.get("completed")
            yield [row["slum"].name, str(row["city"]), row["house"], gap["kind_name"], gap["phase_name"],
                   present.shown_day(day), ". ".join(filter(None, (gap["todo"], gap["note"]))), gap["since"], gap["days"]]


def check_lines(rows):
    for row in rows:
        yield [row["slum"].name, str(row["city"]), row["house"], row["what"], row["label"], row["phase"], row["status"],
               row["by"], row["on"], row["days"]]


def filter_lines(filters, city, total, fresh):
    """What the file holds, for whoever opens it later."""
    checking = filters["view"] == "check"
    lines = [["List", "To check" if checking else "Missing"], ["City", city or "Every city"], ["Slum", filters["q"] or "Every slum"],
             ["House", filters["house"] or "Every house"]]
    if not checking:
        lines.append(["What is missing", GAP_NAMES.get(filters["kind"], "Everything")])
    return lines + [["Papers", total], ["Downloaded", present.shown_moment(timezone.now())], ["AVNI copy of", fresh or "Not known"]]


def clean(values):
    """Text without the control characters Excel refuses."""
    return [ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value for value in values]


def workbook(filters, rows, city="", fresh=""):
    """(file name, content) of the filtered list."""
    checking = filters["view"] == "check"
    columns = CHECK_COLUMNS if checking else MISSING_COLUMNS
    lines = [clean(line) for line in (check_lines(rows) if checking else missing_lines(rows))]
    book = Workbook()
    book.remove(book.active)
    page = report.sheet(book, "To check" if checking else "Missing", [name for name, _ in columns], lines, [width for _, width in columns])
    page.auto_filter.ref = page.dimensions
    report.sheet(book, "Filters used", ["Filter", "Value"], [clean(line) for line in filter_lines(filters, city, len(lines), fresh)], (20, 40))
    content = io.BytesIO()
    book.save(content)
    return "{}-{}.xlsx".format("papers-to-check" if checking else "missing-papers", timezone.localdate().isoformat()), content.getvalue()
