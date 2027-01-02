"""The Excel file of a list page: what its filters show, every page of it, and the filters on a second sheet."""

import io

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook

from verification.services import present, report
from verification.services.missing import clean

CHALLANS = (("Challan", 12), ("Also entered for", 16), ("Comment", 30), ("Delivered", 12), ("Slum", 30), ("Phase", 16), ("Houses", 30),
            ("Houses not found", 10), ("Sponsor", 24), ("Vendor", 30), ("Check", 24), ("At", 18), ("Houses verified", 10),
            ("Houses to verify", 10), ("Bill", 24))
QUEUE = (("Paper", 26), ("State", 26), ("Slum", 30), ("House", 10), ("Phase", 16), ("Paper date", 12), ("Houses", 8), ("Overdue", 10))
PAPERS = (("Paper", 26), ("Phase", 16), ("Houses", 40), ("Slum", 30), ("Uploaded by", 24), ("State", 20), ("Exception", 10), ("Level", 18))
GAPS = (("What", 30), ("Slum", 30), ("House", 10), ("Phase", 16), ("Since", 18))
EVENTS = (("When", 18), ("What", 24), ("Level", 18), ("Paper", 26), ("Houses", 20), ("Slum", 30), ("Who", 20), ("Comment", 60), ("Changed in AVNI", 60))
CHANGES = (("Slum", 30), ("House", 10), ("What", 22), ("Material", 22), ("AVNI now", 18), ("Asked", 18), ("Note", 40), ("Bill", 18), ("Vendor", 30),
           ("Asked by", 20), ("Asked on", 18), ("State", 30))
CHECKS = (("Paper", 40), ("Slum", 30), ("Asked by", 20), ("Bill", 18), ("Asked on", 18), ("Note", 40), ("Sent back on", 18))

STATUSES = {"todo": "Waiting for me", "unchecked": "Not checked yet", "recheck": "Uploaded again, to re-check",
            "next_level": "Checked, waiting for a later level", "open": "Waiting for anyone", "overdue": "Overdue", "rejected": "Sent back",
            "exception": "With exception", "verified": "Verified", "all": "Everything"}


def answer(name, sheets, used):
    """The download. sheets: [(title, ((column, width), ...), rows)]; used: [[filter, value]]."""
    book = Workbook()
    book.remove(book.active)
    total = 0
    for title, columns, rows in sheets:
        lines = [clean(row) for row in rows]
        total += len(lines)
        page = report.sheet(book, title, [column for column, _ in columns], lines, [width for _, width in columns])
        page.auto_filter.ref = page.dimensions
    used = list(used) + [["Rows", total], ["Downloaded", present.shown_moment(timezone.now())]]
    report.sheet(book, "Filters used", ["Filter", "Value"], [clean(line) for line in used], (20, 40))
    content = io.BytesIO()
    book.save(content)
    response = HttpResponse(content.getvalue(), content_type=report.XLSX)
    response["Content-Disposition"] = 'attachment; filename="{}-{}.xlsx"'.format(name, timezone.localdate().isoformat())
    response["Cache-Control"] = "private, no-store"
    return response


def challans(rows):
    for row in rows:
        yield [row["number"] or "No number", ", ".join(row["also_for"]), row["comment"], row["day"].strftime("%d-%m-%Y") if row["day"] else "",
               row["slum"], row["phase_name"] or "Not given", ", ".join(row["houses"]), row["unknown_houses"] or "",
               ", ".join(row["sponsors"]) + (" (not given for some houses)" if row["sponsor_gap"] else "") if row["sponsors"] else "Not given",
               ", ".join(row["vendors"]) or "Not given", row["check"]["name"], row["check"].get("level") or "", row["houses_verified"],
               row["houses_checked"], "; ".join("{} {}".format(bill["number"], bill["status_name"]) for bill in row["bills"]) or "Not on a bill"]


def queue_state(row):
    """The word the list shows for a paper, as drawList in verify.js."""
    if row["todo"]:
        return "Re-check" if row["recheck"] else "To check"
    if row["done"]:
        return "Verified"
    if row["rejected"]:
        return "Sent back"
    return "With " + row["waiting_for"] if row["waiting_for"] else present.SHOWN_STATUS.get(row["status"], row["status"])


def queue(rows):
    for row in rows:
        yield [row["label"], queue_state(row), row["slum"], row["house"], row["phase_name"], row["day"], row["houses"] or "",
               "Overdue" if row["overdue"] else ""]


def papers(rows, sent_back):
    for row in rows:
        yield [row["label"], row["phase_name"], ", ".join("{} ({})".format(one["house"], one["status_name"]) for one in row["houses"]),
               row["slum"], row["uploaded_by"] or "Not recorded", row["status_name"], "Yes" if row["exception"] else "",
               row["level"]["name"] if row["level"] else ""] + (
                   [row["rejected_on"], row["saved_again"]] if sent_back else [row["waiting_days"], "Overdue" if row["overdue"] else ""])


def gaps(rows, closed):
    for row in rows:
        line = [row["kind_name"], row["slum"], row["house"], row["phase_name"], row["since"]]
        if not closed:
            line.append(row["days"])
        elif row["closed_as"] == "excepted":
            line.append("Exception: {}. {} ({}, {})".format(row["category"], row["reason"], row["by"], row["closed"]))
        else:
            line.append("Corrected " + row["closed"])
        yield line + ["\n".join(note["text"] for note in row["team_notes"])]


def events(rows):
    for row in rows:
        words = [row["category"] and row["category"] + ".", row["wrong"] and "Wrong: {}.".format("; ".join(row["wrong"])), row["comment"]]
        yield [row["when"], row["kind_name"], row["level"], row["label"], ", ".join(row.get("houses") or ()), row["slum"], row["who"],
               " ".join(word for word in words if word),
               "; ".join("{}: {} -> {}".format(change["field"], change["before"], change["after"]) for change in row["changes"])]


def changes(rows):
    for row in rows:
        yield [row.slum.name, row.household_number, row.get_what_display(), row.material.name if row.material else "", row.current_value,
               row.asked_value, row.note, row.invoice.bill_number if row.invoice else "", row.invoice.vendor.name if row.invoice else "",
               present.person(row.asked_by), present.shown_moment(row.asked_on),
               "Corrected, waiting for the sync" if row.status == "corrected" else "Open"]


def checks(rows):
    for row in rows:
        yield [row.what, row.item.slum.name, present.person(row.asked_by), row.invoice.bill_number if row.invoice else "",
               present.shown_moment(row.asked_on), row.note, present.shown_moment(row.sent_back)]
