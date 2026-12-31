"""The Changes tab as an Excel file. Old and new values were typed by people, so every cell goes through workbook's guard."""

from django.utils import timezone
from openpyxl import Workbook

from qgis_link.workbook import MAX_LINES, add_sheet, finished, moment_text

STATE_TITLES = {
    "waiting": "Waiting", "data_changed": "Field data changed", "accepted": "Accepted", "done": "Done",
    "refused": "Refused", "withdrawn": "Withdrawn",
}
HEADER = ("Sent", "Person", "Laptop", "City", "Slum", "House", "Answer", "Old value", "New value", "Reason", "State",
          "Answered on", "Answered by", "Note")
WIDTHS = (18, 22, 20, 18, 30, 12, 36, 30, 30, 40, 20, 18, 22, 40)


def change_row(row):
    """`row` is a ChangeRequest with slum_title and city_title."""
    return [moment_text(row.sent_on), row.username, row.laptop_name, row.city_title, row.slum_title, row.house_no, row.column_title,
            row.old_value, row.new_value, row.reason, STATE_TITLES.get(row.state, row.state), moment_text(row.answered_on),
            row.answered_by.username if row.answered_by_id else "", row.note]


def changes_workbook(rows, chosen, now):
    """(filename, bytes, mimetype). `rows` is a queryset, `chosen` the filters in words: [(title, value)]."""
    book = Workbook(write_only=True)
    add_sheet(book, "Changes", HEADER, (change_row(row) for row in rows[:MAX_LINES].iterator()), WIDTHS)
    add_sheet(book, "About", ["What", "Value"],
              [list(pair) for pair in chosen]
              + [["Made on", moment_text(now)],
                 ["The sheet Changes holds the newest {} changes at most.".format(MAX_LINES), ""],
                 ["A change is not in AVNI until its state is Done.", ""]], [52, 40])
    return finished(book, "qgis_changes_{}.xlsx".format(timezone.localtime(now).date().isoformat()))
