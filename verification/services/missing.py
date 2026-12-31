"""The rows of the Missing and to check page, and the same rows as an Excel file. The page and the file are built from
the same rows, so what is downloaded is what the filters show (every page of it)."""

import io

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from mastersheet.sheet.challans import PHASE_NAMES
from mastersheet.sheet.legacy import normalize_household_number
from monitoring import cycles
from verification.models import KIND_NAMES, Item
from verification.services import present, report
from verification.services.gaps import SHOWN_NAMES
from verification.services.mail import GAP_TODO, house_order

MISSING_COLUMNS = (("Slum", 32), ("City", 14), ("House", 10), ("What is missing", 30), ("Phase", 16), ("Material given or paper date", 18),
                   ("What to do", 70), ("Missing since", 17), ("Days", 8), ("Note to the team", 60))
CHECK_COLUMNS = (("Slum", 32), ("City", 14), ("House", 10), ("Paper", 24), ("Details", 40), ("Phase", 16), ("Paper date", 14), ("Where it stands", 22),
                 ("Uploaded by", 26), ("Uploaded on", 17), ("Days", 8))


def gap_days(gaps):
    """{gap id: ISO day} the missing paper belongs to: material given, else the challan's, else completed. A missing
    photo has the date of its paper."""
    gaps = list(gaps)
    photos = [gap.record_uuid for gap in gaps if gap.kind == "no_photo"]
    papers = {(item.kind, item.record_uuid, item.household_uuid): item_day(item)
              for item in Item.objects.filter(record_uuid__in=photos)} if photos else {}
    days = {}
    for gap in gaps:
        detail = gap.detail or {}
        days[gap.pk] = (detail.get("given") or detail.get("challan_day") or detail.get("completed")
                        or papers.get((detail.get("what"), gap.record_uuid, gap.household_uuid)) or "")
    return days


def item_day(item):
    """ISO day of the paper itself; a house on a challan has the challan's date."""
    facts, info = item.facts or {}, item.info or {}
    return facts.get("day") or info.get("challan_day") or info.get("day") or facts.get("form_day") or ""


def item_days(items):
    return {item.pk: item_day(item) for item in items}


def within(rows, days_of, start, end):
    """The rows dated from `start` to `end` (ISO days, either may be blank). Undated rows only show without dates."""
    if not start and not end:
        return rows
    return rows.filter(pk__in=[pk for pk, day in days_of(rows).items()
                               if day and day[:10] >= start and (not end or day[:10] <= end)])


def date_filter(cycle, since, until, choices):
    """The page's date filters, cleaned: `cycle` is a cycle's first day or "custom" (then `from` and `to` count)."""
    found = {"cycle": "", "from": "", "to": "", "start": "", "end": "", "dates": ""}
    if cycle == "custom":
        start, end = iso_day(since), iso_day(until)
        if start and end and start > end:
            start, end = end, start
        words = [word + present.shown_day(day) for word, day in (("from ", start), ("to ", end)) if day]
        return dict(found, cycle=cycle, start=start, end=end, dates=" ".join(words), **{"from": start, "to": end})
    for choice in choices:
        if choice.start.isoformat() == cycle:
            return dict(found, cycle=cycle, start=cycle, end=choice.end.isoformat(), dates=cycles.label(choice))
    return found


def iso_day(text):
    try:
        return cycles.parse(text).isoformat()
    except ValueError:
        return ""


def missing_households(gaps):
    """One row per household with its missing papers, by slum and house number."""
    households, gaps = {}, list(gaps.order_by("slum__name", "first_seen", "id"))
    days = gap_days(gaps)
    for gap, view in zip(gaps, present.gaps(gaps)):
        row = households.setdefault((gap.slum_id, normalize_household_number(gap.household_number)),
                                    {"slum": gap.slum, "city": gap.city, "house": gap.household_number, "gaps": [], "days": 0})
        shown = dict(view, todo=GAP_TODO.get(view["kind"], ("", ""))[0], day=days[gap.pk])
        row["gaps"].append(shown)
        row["days"] = max(row["days"], shown["days"])
    return sorted(households.values(), key=lambda row: (row["slum"].name, house_order(row["house"] or "")))


def check_rows(items):
    """One row per paper waiting for a check."""
    return [{"id": item.pk, "what": KIND_NAMES[item.kind], "label": item.label, "house": item.household_number,
             "slum": item.slum, "city": item.city, "phase": PHASE_NAMES.get(item.phase, ""),
             "status": present.SHOWN_STATUS.get(item.status, item.status), "days": (timezone.now() - item.due_since).days,
             "day": item_day(item), "by": item.uploaded_by, "on": present.shown_moment(item.uploaded_on)}
            for item in items.order_by("slum__name", "due_since", "id")]


def missing_lines(households):
    for row in households:
        for gap in row["gaps"]:
            yield [row["slum"].name, str(row["city"]), row["house"], gap["kind_name"], gap["phase_name"],
                   present.shown_day(gap["day"]), ". ".join(filter(None, (gap["todo"], gap["note"]))), gap["since"], gap["days"], "\n".join(note["text"] for note in gap["team_notes"])]


def check_lines(rows):
    for row in rows:
        yield [row["slum"].name, str(row["city"]), row["house"], row["what"], row["label"], row["phase"],
               present.shown_day(row["day"]), row["status"], row["by"], row["on"], row["days"]]


def filter_lines(filters, city, total, fresh):
    """What the file holds, for whoever opens it later."""
    checking = filters["view"] == "check"
    lines = [["List", "To check" if checking else "Missing"], ["City", city or "Every city"], ["Slum", filters["q"] or "Every slum"],
             ["House", filters["house"] or "Every house"], ["Dates", filters["dates"] or "Every date"]]
    if not checking:
        lines.append(["What is missing", SHOWN_NAMES.get(filters["kind"], "Everything")])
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
