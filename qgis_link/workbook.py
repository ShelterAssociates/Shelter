"""The Excel files. House gaps of a city and the usage panel hold no household detail besides the house number; the list of
change requests holds the old and new values, so only `changes.overview` may say which rows go into it."""

import io
import re

from django.template.defaultfilters import slugify
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font

from qgis_link import gaps, usage

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r", "\n")
NOT_IN_TITLE = re.compile(r"[\[\]:*?/\\']")
TITLE_LENGTH = 31
MAX_LINES = 50000
GAP_LISTS = (
    ("surveyed_not_on_map", "Surveyed, not on the map"),
    ("on_map_not_surveyed", "On the map, not surveyed"),
    ("number_used_twice", "Number used twice on the map"),
    ("on_shop_layer", "On the shop layer"),
)
LISTED_FOR = ("surveyed_not_on_map", "on_map_not_surveyed")


def safe(value):
    """A cell a spreadsheet will never run: text that starts like a formula is kept as text."""
    if value is None:
        return ""
    if not isinstance(value, str):
        return value
    text = ILLEGAL_CHARACTERS_RE.sub("", value)
    return "'" + text if text[:1] in FORMULA_STARTS or text.lstrip()[:1] in FORMULA_STARTS[:4] else text


def sheet_title(name, taken):
    """A sheet name Excel accepts and no other sheet has."""
    base = ILLEGAL_CHARACTERS_RE.sub("", NOT_IN_TITLE.sub(" ", name or "")).strip() or "Slum"
    title, number = base[:TITLE_LENGTH], 1
    while title.lower() in taken:
        number += 1
        end = " ({})".format(number)
        title = base[:TITLE_LENGTH - len(end)] + end
    taken.add(title.lower())
    return title


def add_sheet(book, title, header, rows, widths):
    page = book.create_sheet(title)
    page.freeze_panes = "A2"
    for index, width in enumerate(widths):
        page.column_dimensions[chr(65 + index)].width = width
    cells = []
    for name in header:
        cell = WriteOnlyCell(page, value=safe(name))
        cell.font = Font(bold=True)
        cells.append(cell)
    page.append(cells)
    for row in rows:
        page.append([safe(value) for value in row])


def finished(book, filename):
    content = io.BytesIO()
    book.save(content)
    return filename, content.getvalue(), XLSX


# -- houses and households -----------------------------------------------------

def city_rows(city, counts=None):
    """[{"name", and the lists of gaps.house_gaps}] of the city's slums with a gap, most missing houses first."""
    counts = gaps.city_gaps(city) if counts is None else counts
    wanted = [pk for pk, found in counts.items() if any(found.get(key) for key in LISTED_FOR)]
    rows = [dict(gaps.house_gaps(slum), name=slum.name) for slum in usage.slums_by_id(wanted).values()]
    return sorted(rows, key=lambda row: (-len(row["surveyed_not_on_map"]), row["name"]))


def house_gaps_workbook(city, rows=None):
    """One sheet per slum with its house numbers. `rows` as `city_rows` gives them, which is what None reads."""
    rows = city_rows(city) if rows is None else rows
    book = Workbook(write_only=True)
    taken = {"all slums"}
    add_sheet(book, "All slums", ["Slum", "Houses on the map", "Households"] + [title for _, title in GAP_LISTS],
              [[row["name"], row.get("houses", 0), row.get("households", 0)]
               + [len(row.get(key) or ()) for key, _ in GAP_LISTS] for row in rows], [36, 18, 14, 24, 24, 28, 18])
    for row in rows:
        lists = [list(row.get(key) or ()) for key, _ in GAP_LISTS]
        longest = max(len(numbers) for numbers in lists)
        add_sheet(book, sheet_title(row["name"], taken), [title for _, title in GAP_LISTS],
                  [[numbers[index] if index < len(numbers) else "" for numbers in lists] for index in range(longest)],
                  [26, 26, 28, 20])
    return finished(book, "houses_{}_{}.xlsx".format(slugify(str(city)) or "city", timezone.localdate().isoformat()))


# -- change requests -----------------------------------------------------------

CHANGE_COLUMNS = (("Sent on", 18), ("Person", 22), ("City", 20), ("Slum", 32), ("House", 12), ("Answer", 40), ("Old value", 30),
                  ("New value", 30), ("Reason", 40), ("State", 32), ("Answered by", 22), ("Answered on", 18), ("Note", 40))


def change_row(request):
    city = usage.activity.city_of(request.slum)
    return [moment_text(request.sent_on), request.username, str(city) if city else "", request.slum.name, request.house_no,
            request.column_title, request.old_value, request.new_value, request.reason, request.get_state_display(),
            request.answered_by.get_username() if request.answered_by_id else "", moment_text(request.answered_on), request.note]


def changes_workbook(requests, now):
    """The rows of `changes.overview`, as the page shows them, in one sheet."""
    book = Workbook(write_only=True)
    add_sheet(book, "Changes", [title for title, _ in CHANGE_COLUMNS], (change_row(request) for request in requests[:MAX_LINES]),
              [width for _, width in CHANGE_COLUMNS])
    return finished(book, "qgis_changes_{}.xlsx".format(timezone.localtime(now).date().isoformat()))


# -- usage ---------------------------------------------------------------------

def moment_text(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%d %H:%M") if moment else ""


def line_row(line, names):
    return [moment_text(line.happened_on), line.username, line.laptop_name, usage.activity.TITLES.get(line.kind, line.kind),
            usage.sentence(line, names), str(line.city) if line.city_id else "", line.slum.name if line.slum_id else "",
            moment_text(line.received_on) if usage.sent_later(line) else ""]


def usage_workbook(filters, now):
    """The usage panel as a file: the same figures and the same lines, for the same filters."""
    figures, used, rows = usage.overview(filters, now), usage.in_use(filters), usage.lines(filters)
    shown = dict(figures, quiet_people=", ".join(figures["quiet_people"]))
    names = usage.usernames()
    book = Workbook(write_only=True)
    add_sheet(book, "Overview", ["Figure", "Value"],
              [[title, shown[key]] for key, title in usage.OVERVIEW_TITLES]
              + [["From", filters.start.isoformat() if filters.start else "the start"],
                 ["To", filters.end.isoformat() if filters.end else "now"],
                 ["Made on", moment_text(now)],
                 ["The sheet Lines holds the newest {} lines at most.".format(MAX_LINES), ""],
                 ["Exports, screenshots and copied files are not known to the server and are not counted here.", ""]], [44, 40])
    add_sheet(book, "Cities", ["City", "People", "Last use"],
              [[row["name"], row["people"], moment_text(row["last"])] for row in used["cities"]], [28, 10, 18])
    add_sheet(book, "Slums", ["Slum", "City", "People", "Last use"],
              [[row["name"], row["city"], row["people"], moment_text(row["last"])] for row in used["slums"]], [36, 22, 10, 18])
    add_sheet(book, "Data groups", ["Group", "People", "Last download"],
              [[row["title"], row["people"], moment_text(row["last"])] for row in used["groups"]], [36, 10, 18])
    add_sheet(book, "Lines", ["When", "Person", "Laptop", "Kind", "What", "City", "Slum", "Received later on"],
              (line_row(line, names) for line in rows[:MAX_LINES].iterator()), [18, 22, 22, 24, 70, 20, 32, 18])
    return finished(book, "qgis_usage_{}.xlsx".format(timezone.localtime(now).date().isoformat()))
