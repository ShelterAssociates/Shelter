"""Excel downloads of the invoices dashboard. Only entered and paid bills; dates as dates, amounts as numbers."""

import datetime
import io

import openpyxl
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font

from django.db.models import Count, Q, Sum
from django.utils import timezone

from invoices.dashboard import EVERY_YEAR, completed_not_given, counted, financial_year_start, in_city, unsplit
from invoices.models import ChangeRequest, Invoice, InvoiceEvent, InvoiceHouse, InvoiceLine

KINDS = (
    ("purchase_register", "Purchase register with GST", "Every line of every bill: rate, taxable, CGST, SGST, total"),
    ("cost_per_house", "Cost per house and sponsor", "What each house cost, with its sponsor and project"),
    ("not_billed", "Houses given, not billed", "Ready and waiting challans of every vendor, house by house"),
    ("audit", "Reasons and changes (audit)", "Every change to every bill, the reasons given, and the requests"),
    ("completed_not_given", "Completed, material not given",
     "Completed houses without a phase or an item, with the bills for it; from last financial year on unless a year is chosen"),
)
NOT_GIVEN = "completed_not_given"
DATE = "DD-MMM-YYYY"


def sheet_of(book, title, header, rows, first=False):
    sheet = book.active if first else book.create_sheet()
    sheet.title = title
    sheet.append(header)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in rows:
        sheet.append([float(value) if hasattr(value, "quantize") else value for value in row])
    for line in sheet.iter_rows(min_row=2):
        for cell in line:
            if cell.data_type == "f":
                cell.data_type = "s"
    for column in sheet.iter_cols(min_row=2):
        for cell in column:
            if isinstance(cell.value, (datetime.date, datetime.datetime)):
                cell.number_format = DATE
    sheet.freeze_panes = "A2"
    for column in sheet.columns:
        sheet.column_dimensions[column[0].column_letter].width = min(40, max(10, max(len(str(c.value or "")) for c in column) + 2))
    return sheet


def bills_since(city, since, until):
    return counted(city).filter(bill_date__gte=since, bill_date__lte=until)


def local(moment):
    return timezone.localtime(moment).replace(tzinfo=None)


def purchase_register(city, since, until, today):
    rows = []
    for line in InvoiceLine.objects.filter(invoice__in=bills_since(city, since, until)).select_related(
            "invoice", "invoice__vendor", "material", "slum").order_by("invoice__bill_date", "invoice_id", "id"):
        bill = line.invoice
        rows.append([bill.bill_date, bill.bill_number, bill.vendor.name, bill.vendor.gstin, bill.get_status_display(),
                     line.slum.name, line.material.name, line.get_phase_display(), line.challan_number, line.quantity,
                     line.rate, line.taxable, line.gst_percent, line.cgst, line.sgst, line.line_total])
    taxes = {row["invoice_id"]: row for row in InvoiceLine.objects.filter(invoice__in=bills_since(city, since, until)).values(
        "invoice_id").annotate(cgst=Sum("cgst"), sgst=Sum("sgst"))}
    totals = [[bill.bill_date, bill.bill_number, bill.vendor.name, bill.subtotal, taxes.get(bill.id, {}).get("cgst") or 0,
               taxes.get(bill.id, {}).get("sgst") or 0, bill.gst_total, bill.transport, bill.loading, bill.round_off,
               bill.bill_total, bill.get_status_display(), bill.vendor.gstin, bill.reasons.get("A19", "")]
              for bill in bills_since(city, since, until).order_by("bill_date", "id")]
    return [("Lines", ["Bill date", "Bill no.", "Vendor", "GSTIN", "Status", "Slum", "Material", "Phase", "Challan", "Qty",
                       "Rate", "Taxable", "GST %", "CGST", "SGST", "Line total"], rows),
            ("Bills", ["Bill date", "Bill no.", "Vendor", "Taxable", "CGST", "SGST", "GST", "Transport", "Loading", "Round-off",
                       "Total on the bill", "Status", "GSTIN", "Reason for a difference"], totals)]


def cost_per_house(city, since, until, today):
    rows, carried = [], {}
    for house in InvoiceHouse.objects.filter(line__invoice__in=bills_since(city, since, until), is_active=True).select_related(
            "line__invoice__vendor", "material", "slum", "sponsor", "sponsor_project").order_by("slum__name", "household_key"):
        bill = house.line.invoice
        rows.append([house.slum.name, house.household_number, house.sponsor.organization_name if house.sponsor else "",
                     house.sponsor_project.name if house.sponsor_project else "", house.material.name,
                     house.get_phase_display(), house.quantity, house.share, house.charges_share,
                     house.share + house.charges_share, bill.bill_number, bill.vendor.name, bill.bill_date,
                     house.repeat_reason, house.get_qty_source_display(), house.kit_quantity, house.change_reason])
        carried[bill.id] = carried.get(bill.id, 0) + house.share + house.charges_share
    for bill in bills_since(city, since, until).order_by("bill_date", "id"):
        left = unsplit(bill, carried.get(bill.id, 0))
        if left:
            rows.append(["", "(not split to houses)", "", "", "", "", None, left, 0, left, bill.bill_number, bill.vendor.name,
                         bill.bill_date, "Old bill whose house numbers could not be read", "", None, ""])
    return [("Houses", ["Slum", "House", "Sponsor", "Project", "Material", "Phase", "Qty", "Share", "Transport and round-off",
                        "Cost", "Bill no.", "Vendor", "Bill date", "Repeat", "Qty from", "Kit qty", "Qty changed because"], rows)]


def unpaid(city, since, until, today):
    rows = []
    for bill in counted(city).filter(status="entered").annotate(open_requests=Count(
            "change_requests", filter=Q(change_requests__status__in=("open", "corrected")), distinct=True)).order_by("bill_date"):
        rows.append([bill.bill_date, (today - bill.bill_date).days, bill.bill_number, bill.vendor.name, bill.bill_total,
                     bill.open_requests])
    return [("Unpaid", ["Bill date", "Days", "Bill no.", "Vendor", "Total on the bill", "Open requests"], rows)]


def not_billed(city, since, until, today):
    from invoices.desk import cards

    rows = []
    for card in cards(city, today):
        for group in card["groups"]:
            challan = group["challan"]
            for entry in group["houses"].values():
                rows.append([card["vendor"].name, group["slum"].name if group["slum"] else "", challan["number"],
                             challan["day"], group["phase"], entry["number"], group["state"],
                             "; ".join(problem.text for problem in entry["problems"]) or "; ".join(group["waiting"] or group.get("questions", []))])
    return [("Houses", ["Vendor", "Slum", "Challan", "Challan date", "Phase", "House", "State", "Why it waits"], rows)]


def audit(city, since, until, today):
    bills = in_city(Invoice.objects.filter(bill_date__gte=since, bill_date__lte=until), city)
    events = [[local(event.at), event.invoice.bill_number, event.invoice.vendor.name, event.get_kind_display(),
               (event.user.get_full_name() or event.user.username) if event.user else "System", event.comment]
              for event in InvoiceEvent.objects.filter(invoice__in=bills).select_related(
                  "invoice__vendor", "user").order_by("at")]
    reasons = [[bill.bill_number, bill.vendor.name, code.split(":")[0], text] for bill in bills.select_related("vendor")
               for code, text in sorted((bill.reasons or {}).items())]
    requests = [[local(change.asked_on), change.invoice.bill_number if change.invoice else "",
                 change.household_number, change.get_what_display(), change.current_value, change.asked_value, change.note,
                 change.get_status_display(), change.answer_note]
                for change in ChangeRequest.objects.filter(invoice__in=bills).select_related("invoice").order_by("asked_on")]
    typed = [[house.line.invoice.bill_number, house.line.invoice.vendor.name, house.slum.name, house.household_number,
              house.material.name, house.kit_quantity, house.quantity, house.change_reason]
             for house in InvoiceHouse.objects.filter(line__invoice__in=bills, qty_source="typed").select_related(
                 "line__invoice__vendor", "slum", "material").order_by("line__invoice__bill_date", "household_key")]
    return [("Changes", ["When", "Bill no.", "Vendor", "What", "By", "Comment"], events),
            ("Quantities changed", ["Bill no.", "Vendor", "Slum", "House", "Material", "Kit qty", "Qty on the bill", "Why"], typed),
            ("Reasons", ["Bill no.", "Vendor", "Remark", "Reason"], reasons),
            ("Requests", ["Asked on", "Bill no.", "House", "What", "AVNI", "Asked", "Note", "State", "Answer"], requests)]


BUILDERS = {"purchase_register": purchase_register, "cost_per_house": cost_per_house, "unpaid": unpaid,
            "not_billed": not_billed, "audit": audit}


def not_given(city, today, asked=None):
    """([sheet], first day, last day) of the completed houses with material not given, as their page lists them."""
    rows, since, until = completed_not_given(city, today, asked)
    return [("Houses", ["Slum", "House", "Completed on", "Not given", "Bill no.", "Comment"], [
        [row["slum"], row["house"], row["completed"], ", ".join(row["not_given"]), ", ".join(row["bills"]),
         ILLEGAL_CHARACTERS_RE.sub("", row["comment"])] for row in rows])], since, until


def workbook(kind, city, today, since=None, until=None, asked=None):
    """(file name, bytes) of one download for a city, bills dated from since (default: the financial year's start) to until.
    asked: the filters of the page of houses completed without some material; that file has its own years."""
    if kind == NOT_GIVEN:
        sheets, since, until = not_given(city, today, asked)
        last = until or today
    else:
        since, last = since or financial_year_start(today), until or today
        sheets = BUILDERS[kind](city, since, until or datetime.date.max, today)
    book = openpyxl.Workbook()
    for index, (title, header, rows) in enumerate(sheets):
        sheet_of(book, title, header, rows, first=index == 0)
    out = io.BytesIO()
    book.save(out)
    days = "all-years" if since == EVERY_YEAR else "{}-to-{}".format(since.isoformat(), last.isoformat())
    return "{}-{}-{}.xlsx".format(kind.replace("_", "-"), str(city).lower().replace(" ", "-"), days), out.getvalue()
