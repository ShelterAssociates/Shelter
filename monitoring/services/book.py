"""The Excel of what is still to monitor, or of the whole view with each phase's status."""

import io
from collections import defaultdict

from django.utils import timezone
from django.utils.text import slugify
from openpyxl import Workbook

from monitoring import cycles
from monitoring.services.summary import COMBOS, PHASE_WORDS, challan_rows, combo_label
from verification.services.mail import XLSX, safe

COLUMNS = (
    ("City", 14), ("Slum", 30), ("House number", 14), ("Phases remaining", 16), ("Given on", 26),
    ("From an earlier cycle", 22), ("Days since given", 12), ("Challan", 24), ("Date changed", 24),
    ("Counted in this cycle", 28), ("Edited after the cycle closed by", 30), ("Filled by", 26), ("Last changed by", 26),
    ("Last changed on", 14),
)
STATUS_COLUMN = ("Status per phase", 60)


def joined(house, keep, text):
    """'P1 8 Dec; P3 12 Dec' for the house's phases that pass `keep`, text(row) saying what to write for each."""
    return "; ".join("{} {}".format(PHASE_WORDS[row["phase"]], text(row)) for row in house["phases"] if keep(row))


def challan_text(house):
    rows = [row for row in challan_rows(house) if row["challan_text"]]
    if len({row["challan_text"] for row in rows}) == 1:
        return rows[0]["challan_text"]
    return "; ".join("{} {}".format(PHASE_WORDS[row["phase"]], row["challan_text"]) for row in rows)


def row_of(house, today, everything=False):
    """A household's row; with `everything` the Given on column lists every phase and a Status per phase is added."""
    todo = [row for row in house["phases"] if row["remaining"]]
    oldest = min((cycles.parse(row["given"]) for row in todo), default=None)
    filed = joined(house, lambda row: row["remaining"] and row["filed"], lambda row: "filed " + row["filed"])
    by = {row["modified_by"] for row in house["phases"] if row["backend"]}
    last = next((row for row in house["phases"] if row["modified_by"]), None)
    row = [
        house["city"], house["slum"], house["number"], house["combo_label"],
        joined(house, lambda row: everything or row["remaining"], lambda row: row["given_text"]),
        ", ".join(PHASE_WORDS[phase] for phase in house["carried"]),
        (today - oldest).days if oldest else "", challan_text(house),
        joined(house, lambda row: row["remaining"] and row["changed"], lambda row: "was {}, now {}".format(row["was"], row["given_text"])),
        filed, ", ".join(sorted(by)), last["created_by"] if last else "", last["modified_by"] if last else "",
        last["modified_at"] if last else "",
    ]
    if everything:
        row.append(joined(house, lambda row: True, lambda row: row["status"]))
    return row


def summary_rows(houses):
    slums = defaultdict(lambda: defaultdict(int))
    for house in houses:
        if house["combo"]:
            slums[(house["city"], house["slum"])][house["combo"]] += 1
    rows = []
    for (city, slum), found in sorted(slums.items()):
        rows.append([city, slum, sum(found.values())] + [found.get(combo, 0) for combo in COMBOS])
    return rows


def sheet_of(book, title, header, rows, widths):
    sheet = book.active if book.active.title == "Sheet" else book.create_sheet()
    sheet.title = title
    sheet.append(header)
    for values in rows:
        sheet.append(safe(values))
    sheet.freeze_panes = "D2"
    sheet.auto_filter.ref = sheet.dimensions
    for index, width in enumerate(widths):
        sheet.column_dimensions[chr(ord("A") + index)].width = width


def workbook(name, cycle, houses, today=None, unassigned=None, everything=False):
    """(file name, bytes, mime): sheet Remaining (a household a row, changed dates first; with `everything`, sheet This view
    holds every household given, monitored ones too, with a Status per phase), Summary per slum and, for the data team,
    the cities with no team leader."""
    today = today or timezone.localdate()
    todo = [house for house in houses if house["combo"]]
    book = Workbook()
    columns = COLUMNS + (STATUS_COLUMN,) if everything else COLUMNS
    sheet_of(book, "This view" if everything else "Remaining", [title for title, _ in columns],
             [row_of(house, today, everything) for house in (houses if everything else todo)], [width for _, width in columns])
    head = ["City", "Slum", "Houses"] + [combo_label(combo) for combo in COMBOS]
    rows = summary_rows(todo) or [["Nothing remaining", "", 0] + [0] * len(COMBOS)]
    sheet_of(book, "Summary", head, rows, [14, 30, 10] + [12] * len(COMBOS))
    if unassigned is not None:
        rows = [[row["city"], row["houses"]] for row in unassigned] or [["Every city has a team leader", ""]]
        sheet_of(book, "No team leader", ["City", "Houses to monitor"], rows, [20, 20])
    content = io.BytesIO()
    book.save(content)
    return "monitoring-{}-{}.xlsx".format(slugify(name), slugify(cycles.label(cycle))), content.getvalue(), XLSX
