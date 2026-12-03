"""Run the rows of an upload again, with corrections typed on the page.

The failed rows of the last run are offered (every row when none failed or it
never ran). The corrected rows become a new upload for the same form, so the
first one and its change list stay as they were.
"""

import csv
import os
import re
from collections import namedtuple
from datetime import date, datetime, time
from io import BytesIO

from django.core.files.base import ContentFile
from openpyxl import Workbook

from avni import excel
from avni_console.models import BulkUpdate
from avni_console.services import headers

EDITABLE_CELLS = 600
RETRY_PREFIX = re.compile(r"^retry-\d+-")

Row = namedtuple("Row", "index cells error editable skip")


def failures(bulk):
    """{uuid: error} of the rows that failed in the upload's last run ({} when it left no change list)."""
    path = bulk.result_file_path
    if not path or not os.path.exists(path):
        return {}
    failed = {}
    with open(path, newline="") as handle:
        for line in csv.DictReader(handle):
            if line.get("status") == "failed":
                failed.setdefault(line.get("uuid") or "", line.get("error") or "")
    return failed


def rows_to_retry(bulk):
    """(headers, rows, only_failed): the failed rows of the last run, or every row when none of them failed."""
    header_list, sheet_rows = excel.read_rows(bulk.file.path)
    id_header = next(header for header in header_list if headers.normalize(header) in headers.ID_HEADERS)
    failed = failures(bulk)
    picked = [(index, row) for index, row in enumerate(sheet_rows) if str(row.get(id_header) or "").strip() in failed]
    only_failed = bool(picked)
    if not picked:
        picked = list(enumerate(sheet_rows))
    editable = max(1, EDITABLE_CELLS // len(header_list))
    rows = [Row(index, [text(row.get(header)) for header in header_list],
                failed.get(str(row.get(id_header) or "").strip(), ""), place < editable, False)
            for place, (index, row) in enumerate(picked)]
    return header_list, rows, only_failed


def text(value):
    """A cell as it is typed back into the sheet."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == time(0) else value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def posted(rows, post):
    """The rows with what the page sent: edited cells and the rows left out. Rows not shown stay as they were."""
    return [row._replace(cells=[post.get("cell_{}_{}".format(row.index, column), "").strip() for column in range(len(row.cells))],
                         skip=bool(post.get("skip_{}".format(row.index)))) if row.editable else row
            for row in rows]


def create(bulk, header_list, rows, user):
    """A new upload for the same form from the corrected rows, or ValueError with the message to show."""
    id_column = next(n for n, header in enumerate(header_list) if headers.normalize(header) in headers.ID_HEADERS)
    kept = [row.cells for row in rows if not row.skip]
    if not kept:
        raise ValueError("Every row is left out, so there is nothing to run.")
    if any(not cells[id_column] for cells in kept):
        raise ValueError("Every row needs a uuid. Fill it in or leave the row out.")
    book = Workbook()
    sheet = book.active
    sheet.title = "update"
    sheet.append(header_list)
    for cells in kept:
        sheet.append([cell or None for cell in cells])
    buffer = BytesIO()
    book.save(buffer)

    base, extension = os.path.splitext(RETRY_PREFIX.sub("", bulk.original_name))
    name = "retry-{}-{}".format(bulk.pk, base)[:290] + (extension or ".xlsx")
    retry = BulkUpdate(requested_by=user, form=bulk.form, subject_type=bulk.subject_type, level=bulk.level, program=bulk.program,
                       encounter_type=bulk.encounter_type, original_name=name, headers=header_list,
                       header_map=dict(bulk.header_map or {}), row_count=len(kept))
    retry.file.save(name, ContentFile(buffer.getvalue()))
    retry.save()
    return retry
