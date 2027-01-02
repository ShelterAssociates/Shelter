"""The "Download Excel" button of the lists: the whole list as its page filters it, every page of it."""

import datetime
import io
import re

import openpyxl
from django.http import HttpResponse
from django.utils import timezone

from invoices import bills, marks, rates
from invoices.downloads import local, sheet_of
from invoices.models import InvoiceHouse, InvoiceLine
from invoices.money import house_order

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
BILLS = ["Bill no.", "Bill date", "Vendor", "GST number", "Challan numbers", "Sponsor project", "Vendor bill total", "System total", "Difference", "Status", "Payment",
         "Payment date", "Paper bill collected", "Collected on", "Collected by", "Notes", "From", "Trial", "Added on", "Added by"]


def wanted(request):
    return request.method == "GET" and request.GET.get("format") == "xlsx"


def response(name, sheets, used=()):
    """sheets: [(title, header, rows)]; name: words of the file's name; used: [(filter, what was chosen)]."""
    book, total = openpyxl.Workbook(write_only=True), 0
    for title, header, rows in sheets:
        rows = list(rows)
        total += len(rows)
        sheet_of(book, title, header, rows)
    sheet_of(book, "Filters used", ["Filter", "Value"], [list(pair) for pair in used] + [
        ["Rows", total], ["Downloaded", local(timezone.now())]])
    data = io.BytesIO()
    book.save(data)
    words = re.sub(r"[^a-z0-9]+", "-", " ".join(str(part) for part in name).lower()).strip("-")[:80]
    answer = HttpResponse(data.getvalue(), content_type=XLSX)
    answer["Content-Disposition"] = 'attachment; filename="{}-{}.xlsx"'.format(words, datetime.date.today().isoformat())
    answer["Cache-Control"] = "private, no-store"
    return answer


def joined(pairs):
    """{bill id: its different texts, joined}."""
    found = {}
    for pk, text in pairs:
        if text:
            found.setdefault(pk, set()).add(text)
    return {pk: ", ".join(sorted(texts, key=house_order)) for pk, texts in found.items()}


def projects_of(ids):
    """The sponsor projects of the new form's bills; a sponsor without a project by its own name."""
    rows = InvoiceHouse.objects.filter(line__invoice__in=ids, line__invoice__source="page").order_by().values_list(
        "line__invoice", "sponsor_project__name", "sponsor__organization_name", "avni_sponsor_name").distinct()
    return joined((pk, project or sponsor or name) for pk, project, sponsor, name in rows)


def bill_rows(found):
    """A row for each bill of a queryset, as BILLS names them."""
    found = list(found.select_related("vendor", "collected_by", "created_by", "old_sponsor_project"))
    ids = [bill.pk for bill in found]
    notes, projects = marks.notes_of(ids), projects_of(ids)
    challans = joined(InvoiceLine.objects.filter(invoice__in=ids).order_by().values_list("invoice", "challan_number").distinct())
    for bill in found:
        marked = bill.status in marks.MARKED
        yield [bill.bill_number, bill.bill_date, bill.vendor.name, bill.vendor.gstin, challans.get(bill.pk, ""),
               bill.old_sponsor_project.name if bill.old_sponsor_project else projects.get(bill.pk, ""), bill.bill_total, bill.system_total,
               bills.difference(bill), bill.get_status_display(),
               marks.PAYMENT_WORDS.get(bill.status, ""), bill.payment_date,
               ("Yes" if bill.collected_on else "No") if marked else "", local(bill.collected_on) if marked and bill.collected_on else None,
               marks.person(bill.collected_by) if marked and bill.collected_on else "", marks.notes_text(notes.get(bill.pk, [])),
               "Old screen" if bill.source == "copied" else "New form", "Trial" if bill.is_practice else "",
               local(bill.created_on), marks.person(bill.created_by)]


def bills_file(name, found, used):
    return response(name, [("Bills", BILLS, bill_rows(found))], used)


def vendors_file(city, vendors, waiting_names):
    return response(("vendors", city), [
        ("Vendors", ["Vendor", "GST number", "GST", "Phone", "Email", "Rates", "AVNI names", "Last bill", "State"],
         [[item.name, item.gstin, item.get_gst_mode_display(), item.phone, item.email, item.rates_count, item.names, item.last_bill,
           "On" if item.is_active else "Switched off"] for item in vendors]),
        ("AVNI names not matched", ["AVNI vendor name"], [[name] for name in waiting_names])], [("City", str(city))])


def kit_sheet(rows):
    return ("Kits", ["City", "Case", "Phase", "Material", "Per house", "From", "Set by"],
            [[str(row.city), row.get_kit_type_display(), row.get_phase_display(), row.material.name, row.qty_per_house, row.valid_from,
              marks.person(row.created_by)] for row in rows])


def materials_file(rows, kits):
    return response(("materials and kits",), [
        ("Materials", ["Material", "Phase", "Unit", "Order", "Quantity from", "Vendors with a rate", "State"],
         [[row["material"].name, row["material"].get_phase_display(), row["material"].get_unit_display(), row["material"].display_order,
           "AVNI: " + row["count"] if row["count"] else "Kit", ", ".join(row["vendors"]), "On" if row["material"].is_active else "Off"]
          for row in rows]), kit_sheet(kits)], [("Kits", "The cities you bill for")])


def kits_file(city, rows):
    return response(("kits", city), [kit_sheet(rows)], [("City", str(city))])


RATE_STATES = {"in_use": "In use", "stopped": "Stopped", "later": "Coming later"}


def rates_file(vendor, today):
    """Every rate the vendor ever had, the newest of a material first."""
    found = []
    for item in rates.versions(vendor, today):
        for entry in item["entries"]:
            row = entry["row"]
            state = "Stop" if entry["stop"] else "In use" if entry["current"] else "Coming later" if entry["later"] else "Earlier rate"
            found.append([item["material"].name, item["material"].get_phase_display(), item["material"].get_unit_display(),
                          None if entry["stop"] else row.rate, None if entry["stop"] else row.gst_percent, row.valid_from, state,
                          RATE_STATES[item["state"]], entry.get("change"), "V{}".format(entry["number"]) if entry["number"] else "Not locked",
                          marks.person(row.created_by), local(row.created_on)])
    return response(("rates", vendor.name), [("Rates", [
        "Material", "Phase", "Unit", "Rate before GST", "GST %", "From", "This rate", "The material today", "Change %", "Version",
        "Added by", "Added on"], found)], [("Vendor", vendor.name)])
