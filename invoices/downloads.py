"""Excel downloads of the invoices pages. Only entered and paid bills; dates as dates, amounts as numbers."""

import datetime
import io
import itertools
from collections import namedtuple

import openpyxl
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from django.db.models import Case, Count, Q, Sum, When
from django.utils import timezone

from invoices import house_report, marks
from invoices.dashboard import EVERY_YEAR, completed_not_given, counted, financial_year_start, in_city, unsplit
from invoices.models import PHASE_NAMES, QTY_SOURCES, ChangeRequest, Invoice, InvoiceEvent, InvoiceHouse, InvoiceLine
from utils import day_range

HOUSE_WISE, SUMMARY, PIVOT = "house_wise", "summary", "pivot"
KINDS = (
    (HOUSE_WISE, "House wise report", "One row per house and material, with the columns of the old report, plus status, "
                                      "paper bill, payment and notes"),
    (SUMMARY, "Summary", "Totals by vendor, slum, house, material, sponsor, phase, month and billing cycle, and houses given and billed"),
    ("purchase_register", "Purchase register with GST", "Every line of every bill: rate, taxable, CGST, SGST, total"),
    ("cost_per_house", "Cost per house and sponsor", "What each house cost, with its sponsor and project"),
    ("not_billed", "Houses given, not billed", "Ready and waiting challans of every vendor, house by house"),
    ("audit", "Reasons and changes (audit)", "Every change to every bill, the reasons given, and the requests"),
    ("completed_not_given", "Completed, material not given",
     "Completed houses without a phase or an item, with the bills for it; from last financial year on unless a year is chosen"),
)
NOT_GIVEN = "completed_not_given"

Old = namedtuple("Old", "name where kind sheet pivot same different")
PREVIEW = "preview"
PAGES = {"bills": "bills", "vendors": "vendors", "rates": "vendors", "materials": "materials"}
NEW_NAMES = dict([(kind, name) for kind, name, text in KINDS], pivot="Pivot table", preview="Rows of the house wise report, on this page",
                 bills="All bills, Download Excel", vendors="Vendors, Download Excel", materials="Materials and kits, Download Excel",
                 rates="Vendors, open the vendor, tab Rates", database="The same lists, as before")
OVERVIEW, QUICK = "Old Invoices overview", "Old Invoices overview, Pivot Table, Quick views"
MASTERSHEET, DATABASE = "Mastersheet, Download menu", "Database administration, Download all as Excel"
# Every old download of Accounts and the one that takes its place: the Downloads page and the guide in docs/invoices.md show this list.
OLD_DOWNLOADS = (
    Old("Download Excel", OVERVIEW, HOUSE_WISE, "House wise", None,
        "The same 21 columns in the same order, one row for each house and material.",
        "Bills of the new form are in it too. New columns come after the old ones: unit, round-off, challan, paper bill, payment and notes."),
    Old("Preview", OVERVIEW, PREVIEW, "", None, "Every row of the file, before you download it.",
        "25 rows to a page. Search by bill, challan or house number; sort in the file."),
    Old("Pivot Table and its Download Excel (pivot_summary.xlsx)", OVERVIEW, PIVOT, "Pivot", {},
        "Choose the rows, the columns and what to add up, and see it before you download it.",
        "One choice for the rows and one for the columns. For an average, use the house wise report in Excel."),
    Old("Vendor × Month, sum of Amount", QUICK, SUMMARY, "Vendor and month", {"rows": "vendor", "cols": "month", "value": "amount"},
        "Vendors down the side, months across.", "The sheet adds the round-off. Show here leaves it out, as the old one did."),
    Old("Slum, sum of Transport Charges", QUICK, SUMMARY, "By slum", {"rows": "slum", "cols": "", "value": "transport"},
        "Column Transport Charges.", "Bills, houses, unloading, tax and amount stand beside it."),
    Old("Vendor, total Amount", QUICK, SUMMARY, "By vendor", {"rows": "vendor", "cols": "", "value": "amount"},
        "Column Amount.", "Paid and not paid stand beside it."),
    Old("Donor / Funder, total Amount", QUICK, SUMMARY, "By sponsor", {"rows": "donor", "cols": "", "value": "amount"},
        "Column Amount.", "For a bill of the new form it is the sponsor the house was billed to."),
    Old("Material type, total Amount", QUICK, SUMMARY, "By material", {"rows": "material", "cols": "", "value": "amount"},
        "Column Amount.", "The quantity of each material stands beside it."),
    Old("City × Material, sum of Gross Amount", QUICK, SUMMARY, "By material", {"rows": "material", "cols": "", "value": "gross"},
        "Column Gross Amount.", "For the one city chosen at the top of the page."),
    Old("Accounts Data tables, Excel", "Mastersheet reports", SUMMARY, "Houses given and billed; Given and billed by ward", None,
        "Houses given and houses on a bill, for each phase.",
        "The old tables count bills of the old screen only. This file counts old and new bills."),
    Old("Accounts, households by phase", MASTERSHEET, HOUSE_WISE, "House wise", None,
        "Choose the slum above: the bills, amount and payment of each house.",
        "The Mastersheet file has bills of the new form only after the change-over, so use this one for money. It still has the "
        "agreement, delivery and monitoring dates."),
    Old("Challans", MASTERSHEET, "purchase_register", "Lines", None,
        "Choose the slum above: each challan number with its bill.",
        "The Mastersheet file has bills of the new form only after the change-over. It still has the photos and monitoring of each "
        "delivery. Challans without a bill are in Houses given, not billed."),
    Old("Excel(ALL) and Excel(Flagged records)", "Old Progress tracking page and Summary view", SUMMARY, "By house", None,
        "The bill numbers of each house.",
        "With what each phase cost. The survey and toilet columns stay in the Mastersheet file, which has bills of the new form only "
        "after the change-over."),
    Old("Invoices list", DATABASE, "bills", "", None, "Vendor, bill number, challan numbers, date and sponsor project of each bill.",
        "Totals, payment, paper bill and notes are added. One city at a time; the old list has every city."),
    Old("Invoice items list", DATABASE, "purchase_register", "Lines", None,
        "One row for each line of a bill: material, phase, slum, house numbers, unit, rate, tax and total.",
        "Qty is for the whole line; the old list has the quantity of one house. The House wise report has it house by house."),
    Old("Vendors list", DATABASE, "vendors", "", None, "Name, GST number, phone and email.",
        "AVNI names, number of rates and the last bill are added. One city at a time."),
    Old("Material types list", DATABASE, "materials", "", None, "The materials and their order.",
        "Phase, unit, vendors with a rate and the kits are added. The description is only in the old list."),
    Old("Vendor types list and Vendor to household invoice details", DATABASE, "database", "", None, "Nothing changed.",
        "These are not bills, so they are in no new file. Their own download stays."),
    Old("Download Excel, to fill in rates", "A vendor's page, tab Rates", "rates", "", None,
        "The button is now called Download the format: fill it in and upload it.",
        "Download Excel on the same tab now gives every rate the vendor ever had."),
)
OLD_NOTES = (
    "With one slum chosen, the old file put the whole transport and unloading of a bill in the file of each of its slums. The new "
    "files give each slum only its own part, so the Amount of one slum can be lower. The total of a city is the same.",
    "On the old page, blank dates meant every date. This page opens on this financial year; choose Every date for all bills.",
)


def old_to_new():
    """OLD_DOWNLOADS as rows of text: old name, where it was, the new one, the same, different."""
    return [(old.name, old.where, NEW_NAMES[old.kind] + (", sheet " + old.sheet if old.sheet else ""), old.same, old.different)
            for old in OLD_DOWNLOADS]


QTY_FROM = dict(QTY_SOURCES)
DATE, MOMENT = "DD-MMM-YYYY", "DD-MMM-YYYY HH:MM"
UNSAFE = ("=", "+", "-", "@", "#", "\t", "\r")
MOST_TEXT = 32000


WIDTH_ROWS = 300


class Styled:
    """Ready cells of one sheet, used again for the same value: a day, or a text that must never be read as a formula."""

    def __init__(self, sheet):
        self.sheet, self.made = sheet, {}

    def cell(self, value):
        found = self.made.get((type(value), value))
        if found is None:
            found = WriteOnlyCell(self.sheet, value=value)
            if isinstance(value, str):
                found.data_type = "s"
                found.quotePrefix = value[:1] != "#"
            else:
                found.number_format = MOMENT if isinstance(value, datetime.datetime) else DATE
            self.made[type(value), value] = found
        return found

    def ready(self, value):
        if value is None or value == "":
            return None
        if isinstance(value, str):
            value = ILLEGAL_CHARACTERS_RE.sub("", value)[:MOST_TEXT]
            return self.cell(value) if value[:1] in UNSAFE else value
        if isinstance(value, datetime.date):
            return self.cell(value)
        return float(value) if hasattr(value, "quantize") else value


def width_of(values):
    return min(40, max(10, max(len(str("" if value is None else value)) for value in values) + 2))


def sheet_of(book, title, header, rows):
    """A sheet of a write-only book: the rows may be a generator and are written as they come."""
    sheet, rows = book.create_sheet(title), iter(rows)
    first = list(itertools.islice(rows, WIDTH_ROWS))
    for index, name in enumerate(header):
        sheet.column_dimensions[get_column_letter(index + 1)].width = width_of([name] + [row[index] for row in first if index < len(row)])
    sheet.freeze_panes = "A2"
    styled, head = Styled(sheet), []
    for name in header:
        cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub("", str(name)))
        cell.font, cell.data_type = Font(bold=True), "s"
        head.append(cell)
    sheet.append(head)
    for row in itertools.chain(first, rows):
        sheet.append([styled.ready(value) for value in row])
    return sheet


def bills_since(city, since, until, filters=None):
    """The whole bills of a file: every one of the dates, or those with a line in the page's filters."""
    if filters:
        return house_report.whole_bills(filters)
    return counted(city).filter(bill_date__gte=since, bill_date__lte=until)


PAPER = ["Paper bill collected", "Collected on", "Payment", "Payment date", "Notes"]


def paper(bill, notes):
    """The columns of PAPER for a bill."""
    return list(house_report.collected(bill)) + [house_report.payment(bill), bill.payment_date, notes.get(bill.pk, "")]


def local(moment):
    return timezone.localtime(moment).replace(tzinfo=None)


def purchase_register(city, since, until, today, filters=None):
    bills = list(bills_since(city, since, until, filters).order_by("bill_date", "id"))
    by_id = {bill.pk: bill for bill in bills}
    ids, notes = list(by_id), house_report.notes_of(list(by_id))
    units, numbers, other = house_report.units_of(ids), {}, house_report.also_in(ids, city)
    for line_id, number in InvoiceHouse.objects.filter(line__invoice__in=ids).order_by("id").values_list("line_id", "household_number"):
        numbers.setdefault(line_id, []).append(number)

    def body():
        for line in InvoiceLine.objects.filter(invoice__in=ids).select_related("material", "slum").defer(
                "reasons").order_by("invoice__bill_date", "invoice_id", "id").iterator():
            bill = by_id[line.invoice_id]
            yield [bill.bill_date, bill.bill_number, bill.vendor.name, bill.vendor.gstin, bill.get_status_display(),
                   line.slum.name, line.material.name, line.get_phase_display(), line.challan_number,
                   ", ".join(numbers.get(line.id, ())), line.quantity, units.get(line.id, ""), line.rate, line.taxable, line.gst_percent, line.cgst, line.sgst, line.line_total] + paper(bill, notes)

    taxes = {row["invoice_id"]: row for row in InvoiceLine.objects.filter(invoice__in=ids).order_by().values(
        "invoice_id").annotate(cgst=Sum("cgst"), sgst=Sum("sgst"))}
    totals = [[bill.bill_date, bill.bill_number, bill.vendor.name, bill.subtotal, taxes.get(bill.id, {}).get("cgst") or 0,
               taxes.get(bill.id, {}).get("sgst") or 0, bill.gst_total, bill.transport, bill.loading, bill.round_off,
               bill.bill_total, bill.get_status_display(), bill.vendor.gstin, (bill.reasons or {}).get("A19", "")]
              + paper(bill, notes) + [house_report.source_name(bill) + (", trial" if bill.is_practice else ""), other.get(bill.pk, "")]
              for bill in bills]
    return [("Lines", ["Bill date", "Bill no.", "Vendor", "GSTIN", "Status", "Slum", "Material", "Phase", "Challan", "House numbers", "Qty",
                       "Unit", "Rate", "Taxable", "GST %", "CGST", "SGST", "Line total"] + PAPER, body()),
            ("Bills", ["Bill date", "Bill no.", "Vendor", "Taxable", "CGST", "SGST", "GST", "Transport", "Loading", "Round-off",
                       "Total on the bill", "Status", "GSTIN", "Reason for a difference"] + PAPER + ["From", "Also in city"], totals)]


COST_FIELDS = ("slum_id", "avni_sponsor_name", "slum__name", "household_number", "sponsor__organization_name", "sponsor_project__name", "material__name", "phase",
               "quantity", "share", "charges_share", "line__invoice_id", "repeat_reason", "qty_source", "kit_quantity", "change_reason")


def cost_per_house(city, since, until, today, filters=None):
    bills = list(bills_since(city, since, until, filters).order_by("bill_date", "id"))
    by_id = {bill.pk: bill for bill in bills}
    notes, other = house_report.notes_of(list(by_id)), house_report.also_in(list(by_id), city)
    old_projects = dict(Invoice.objects.filter(pk__in=list(by_id)).exclude(old_sponsor_project=None).values_list("pk", "old_sponsor_project__name"))

    def body():
        carried = {}
        funders = house_report.Funders(set(InvoiceLine.objects.filter(invoice__in=list(by_id)).order_by().values_list("slum_id", flat=True).distinct()))
        for (slum_id, avni_name, slum, number, sponsor, project, material, phase, quantity, share, charges, pk, repeat, source, kit, why) in \
                InvoiceHouse.objects.filter(line__invoice__in=list(by_id)).filter(
                    Q(is_active=True) | Q(line__invoice__is_practice=True)).order_by("slum__name", "household_key", "id").values_list(
                    *COST_FIELDS).iterator():
            bill = by_id[pk]
            carried[pk] = carried.get(pk, 0) + share + charges
            project = project or old_projects.get(pk, "")
            sponsor = sponsor or avni_name or funders.donor(bill.source, slum_id, number, project, "", "")
            yield [slum, number, sponsor, project, material, PHASE_NAMES[phase], quantity, share, charges, share + charges,
                   bill.bill_number, bill.vendor.name, bill.bill_date, repeat, QTY_FROM[source], kit, why] + paper(bill, notes) + [other.get(pk, "")]
        for bill in bills:
            left = unsplit(bill, carried.get(bill.id, 0))
            if left:
                yield ["", "(not split to houses)", "", "", "", "", None, left, 0, left, bill.bill_number, bill.vendor.name,
                       bill.bill_date, "Old bill with a house written twice on a line" if left < 0 else
                       "Old bill whose house numbers could not be read", "", None, ""] + paper(bill, notes) + [other.get(bill.pk, "")]

    return [("Houses", ["Slum", "House", "Sponsor", "Project", "Material", "Phase", "Qty", "Share", "Transport and round-off",
                        "Cost", "Bill no.", "Vendor", "Bill date", "Repeat", "Qty from", "Kit qty", "Qty changed because"] + PAPER + ["Also in city"],
             body())]


def unpaid(city, since, until, today, filters=None):
    open_bills = (house_report.whole_bills(filters) if filters else counted(city)).filter(status="entered")
    rows, notes = [], house_report.notes_of(open_bills.values("pk"))
    for bill in open_bills.annotate(open_requests=Count(
            Case(When(change_requests__status__in=("open", "corrected"), then="change_requests__id")), distinct=True)).order_by("bill_date"):
        rows.append([bill.bill_date, (today - bill.bill_date).days, bill.bill_number, bill.vendor.name, bill.bill_total,
                     bill.open_requests] + paper(bill, notes))
    return [("Unpaid", ["Bill date", "Days", "Bill no.", "Vendor", "Total on the bill", "Open requests"] + PAPER, rows)]


def not_billed(city, since, until, today, filters=None):
    from invoices.desk import cards

    rows = []
    for card in cards(city, today):
        if filters and filters["vendor"] not in (None, card["vendor"].id):
            continue
        for group in card["groups"]:
            if filters and filters["slum"] not in (None, group["slum"].id if group["slum"] else 0):
                continue
            challan = group["challan"]
            for entry in group["houses"].values():
                rows.append([card["vendor"].name, group["slum"].name if group["slum"] else "", challan["number"],
                             challan["day"], PHASE_NAMES.get(group["phase"], group["phase"]), entry["number"], group["state"],
                             "; ".join(problem.text for problem in entry["problems"]) or "; ".join(group["waiting"] or group.get("questions", []))])
    return [("Houses", ["Vendor", "Slum", "Challan", "Challan date", "Phase", "House", "State", "Why it waits"], rows)]


def audit(city, since, until, today, filters=None):
    bills = house_report.whole_bills(filters, every=True) if filters else in_city(
        Invoice.objects.filter(bill_date__gte=since, bill_date__lte=until), city)
    events = [[local(event.at), event.invoice.bill_number, event.invoice.vendor.name, event.get_kind_display(),
               marks.person(event.user), marks.event_text(event)]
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


def report_of(filters, city, since, until):
    """The page's filters, or those of a plain link: the city and its days."""
    if filters:
        return filters
    days = {"cycle": "custom", "from": "" if since == EVERY_YEAR else since.isoformat(),
            "to": "" if until == datetime.date.max else until.isoformat()}
    return house_report.read(days, city)


def house_wise(city, since, until, today, filters=None):
    """The rows are written as they are read; the sheet about the file comes last, when everything is added up."""
    asked, sums, name = report_of(filters, city, since, until), house_report.Sums(), str(city)

    def body():
        for row in house_report.rows(asked):
            sums.add(row)
            yield house_report.cells(row, name)

    yield "House wise", house_report.HEADER, body()
    yield ("About this file",) + house_report.totals_sheet(asked, sums, local(timezone.now()))


SUMMARY_SHEETS = (("By vendor", "vendor"), ("By slum", "slum"), ("By material", "material"), ("By sponsor", "donor"),
                  ("By sponsor project", "project"), ("By phase", "phase"), ("By month", "month"),
                  ("By billing cycle", "cycle"), ("By financial year", "year"))
SUMMARY_CROSSES = (("Vendor and month", "vendor", "month", "total"), ("Slum and material", "slum", "material", "gross"),
                   ("Sponsor and month", "donor", "month", "total"))


def summary(city, since, until, today, filters=None):
    asked, sums = report_of(filters, city, since, until), house_report.Sums()
    tables = [(title, house_report.Table(field)) for title, field in SUMMARY_SHEETS]
    tables += [(title, house_report.Cross(down, across, value)) for title, down, across, value in SUMMARY_CROSSES]
    tables += [("By house", house_report.Houses()), ("Houses given and billed", house_report.GivenAndBilled(asked)),
               ("Given and billed by ward", house_report.GivenAndBilled(asked, wards=True))]
    for row in house_report.rows(asked):
        sums.add(row)
        for title, table in tables:
            table.add(row)
    return [("About this file",) + house_report.totals_sheet(asked, sums, local(timezone.now()))] + [
        (title,) + table.sheet() for title, table in tables]


def pivot(city, since, until, today, filters=None, choice=None):
    asked, sums = report_of(filters, city, since, until), house_report.Sums()
    choice = choice or house_report.PIVOT
    table = house_report.Cross(choice["rows"], choice["cols"], choice["value"])
    for row in house_report.rows(asked):
        sums.add(row)
        table.add(row)
    return [("Pivot",) + table.sheet(), ("About this file",) + house_report.totals_sheet(asked, sums, local(timezone.now()))]


BUILDERS = {HOUSE_WISE: house_wise, SUMMARY: summary, PIVOT: pivot, "purchase_register": purchase_register, "cost_per_house": cost_per_house, "unpaid": unpaid,
            "not_billed": not_billed, "audit": audit}


def not_given(city, today, asked=None):
    """([sheet], first day, last day) of the completed houses with material not given, as their page lists them."""
    rows, since, until = completed_not_given(city, today, asked)
    asked = asked or {}
    chosen, every = day_range.read(asked), "all" in (asked.get("cycle"), asked.get("fy"))
    used = [["City", str(city)], ["Completed on", "Every date" if every else chosen["dates"] or "This and last financial year"],
            ["Not given", PHASE_NAMES.get(asked.get("phase"), "Any phase")],
            ["Bill for it", {"yes": "With a bill", "no": "Without a bill"}.get(asked.get("bill"), "With or without")],
            ["House no.", asked.get("house") or "Every house"], ["Houses", len(rows)]]
    return [("Houses", ["Slum", "House", "Completed on", "Not given", "Bill no.", "Comment"], [
        [row["slum"], row["house"], row["completed"], ", ".join(row["not_given"]), ", ".join(row["bills"]),
         ILLEGAL_CHARACTERS_RE.sub("", row["comment"])] for row in rows]), ("Filters used", ["Filter", "Value"], used)], since, until


def days_of(since, last):
    if since == EVERY_YEAR:
        return "all-years" if last == datetime.date.max else "up-to-{}".format(last.isoformat())
    return "{}-to-{}".format(since.isoformat(), last.isoformat())


def workbook(kind, city, today, since=None, until=None, asked=None, filters=None, choice=None):
    """(file name, bytes) of one download for a city, bills dated from since (default: the financial year's start) to until.
    asked: the filters of the page of houses completed without some material; that file has its own years.
    filters: those of the Downloads page (house_report.read); choice: what the pivot adds up."""
    part = ""
    if kind == NOT_GIVEN:
        sheets, since, until = not_given(city, today, asked)
        last = until or (datetime.date.max if since == EVERY_YEAR else today)
    else:
        if filters:
            dates = filters["dates"]
            since, until = dates["since"] or EVERY_YEAR, dates["until"]
            last = until or (datetime.date.max if since == EVERY_YEAR else today)
            part = "-filtered" if len(house_report.query(filters)) > 2 + len(day_range.query(dates)) - bool(dates["cycle"]) else ""
        else:
            since = since or financial_year_start(today)
            last = until or today
        more = {"choice": choice} if kind == PIVOT else {}
        sheets = BUILDERS[kind](city, since, until or datetime.date.max, today, filters, **more)
    book = openpyxl.Workbook(write_only=True)
    for title, header, rows in sheets:
        sheet_of(book, title, header, rows)
    out = io.BytesIO()
    book.save(out)
    days = today.isoformat() if kind == "not_billed" else days_of(since, last)        # that list has no dates: it is as of today
    return "{}-{}-{}{}.xlsx".format(kind.replace("_", "-"), str(city).lower().replace(" ", "-"), days,
                                    part), out.getvalue()
