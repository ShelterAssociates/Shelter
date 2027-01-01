"""Excel in and out: reading an uploaded sheet as text, trying an upload without saving it, and the look of our files."""

import datetime
import io

import openpyxl
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font, PatternFill

from utils.uploads import file_extension, validate_spreadsheet

MAX_ROWS = 1000
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class SheetProblem(Exception):
    """The file as a whole cannot be used; the text says why."""


class Wrong(Exception):
    """One row cannot be used; the text says why."""


class Undo(Exception):
    pass


def tried(work):
    """Runs work() for real and takes everything back, so a check sees exactly what saving would do."""
    try:
        with transaction.atomic():
            work()
            raise Undo
    except Undo:
        pass


def cell_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.strftime("%Y-%m-%d")
    return ILLEGAL_CHARACTERS_RE.sub("", str(value)).replace("\r\n", "\n").strip()


def plain(header):
    return " ".join(str(header or "").replace("*", " ").split()).lower()


def read(upload, sheet_name, columns, needed):
    """[{column key: text, "row": n}] of the sheet, blank rows left out. columns: [(key, heading)]. A column that is not
    in the sheet is not in the rows either, so that what it stands for stays as it is."""
    try:
        validate_spreadsheet(upload)
    except ValidationError as problem:
        raise SheetProblem(problem.messages[0])
    if file_extension(upload.name) != "xlsx":
        raise SheetProblem("Save the file as .xlsx and upload that.")
    try:
        book = openpyxl.load_workbook(upload, read_only=True, data_only=True)
    except Exception:  # noqa: BLE001 - whatever is wrong inside, the office can only make a new file
        raise SheetProblem("This file could not be read. Download the template and copy your rows into it.")
    sheet = book[sheet_name] if sheet_name in book.sheetnames else book.worksheets[0]
    lines = sheet.iter_rows(values_only=True)
    header = [plain(cell) for cell in next(lines, ())]
    places = {key: header.index(plain(heading)) for key, heading in columns if plain(heading) in header}
    missing = [heading for key, heading in columns if key in needed and key not in places]
    if missing:
        raise SheetProblem("The sheet has no column {}.".format(", ".join(missing)))
    rows = []
    for number, line in enumerate(lines, 2):
        found = {key: cell_text(line[place]) if place < len(line) else "" for key, place in places.items()}
        if not any(found.values()):
            continue
        if len(rows) >= MAX_ROWS:
            raise SheetProblem("At most {} rows at a time.".format(MAX_ROWS))
        found["row"] = number
        rows.append(found)
    if not rows:
        raise SheetProblem("The sheet has no rows under its headings.")
    return rows


def yes(text, default=False):
    """True or False of a yes/no cell; None when it is neither."""
    word = text.strip().lower()
    if not word:
        return default
    return True if word in ("yes", "y", "1", "true") else False if word in ("no", "n", "0", "false") else None


def head_row(sheet, width=None):
    """Bold headings on a light ground."""
    for cell in sheet[1]:
        cell.font, cell.fill = Font(bold=True), PatternFill("solid", fgColor="E6ECF2")
        if width:
            sheet.column_dimensions[cell.column_letter].width = width


def saved(book):
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()


def download(name, content):
    response = HttpResponse(content, content_type=XLSX)
    response["Content-Disposition"] = 'attachment; filename="{}"'.format(name)
    return response


def counted(plan):
    """(added, changed) of a checked list."""
    return sum(entry["action"] == "add" for entry in plan), sum(entry["action"] == "change" for entry in plan)


def changes(before, after, private=()):
    """["Team: Field, now Office", "Personal email: emptied"] between two {heading: text}. Private ones without the text."""
    found = []
    for name, now in after.items():
        old = before.get(name, "")
        if old == now:
            continue
        if not now:
            found.append("{}: emptied".format(name))
        elif name in private or max(len(old), len(now)) > 60:
            found.append("{}: changed".format(name))
        else:
            found.append("{}: {}{}".format(name, old + ", now " if old else "", now))
    return found
