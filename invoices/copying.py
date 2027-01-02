"""Copy the old screen's bills into the invoices tables: idempotent, never overwriting a bill changed in the new page."""

import hashlib
import json
import logging
from collections import Counter
from decimal import Decimal

import openpyxl
from django.db import IntegrityError, transaction
from django.db.models import F, Sum
from django.utils import timezone

from invoices import bills, money
from invoices.compose import challan_from
from invoices.models import BOTH, TRIAL, Invoice, InvoiceEvent, InvoiceHouse, InvoiceLine, Material, Vendor, bill_key, house_key
from invoices.seeding import OLD_PHASES, material_phase, tidy_name
from mastersheet.models import Invoice as OldInvoice
from mastersheet.models import household_list, stored_household_number

logger = logging.getLogger(__name__)
REPEAT = "copied from old screen"
RATE_STEP = Decimal("0.0001")
QUANTITY_STEP = Decimal("0.001")
NEARLY = Decimal("0.05")
NO_CHALLAN = "No challan (old screen)"
COPY_KINDS = ("copied", "recopied")
# Kept over a copy, and no change of the bill itself; a shift changes the old bill too (shifted_bills).
MARK_KINDS = ("note", "collected", "uncollect", "payment", "shifted")


class Report:
    """What a copy did, bill by bill, for the replay workbook and the 9 AM summary."""

    def __init__(self):
        self.rows, self.copied, self.updated, self.unchanged, self.conflicts = [], [], [], [], []
        self.deleted_in_old, self.both_screens, self.no_challan, self.skipped_houses, self.repeats = [], [], [], [], []
        self.created_vendors, self.created_materials, self.failed = [], [], []
        self.dates_removed = []


def steady(value):
    """A float in 15 digits, as the old PostgreSQL gives it: a newer one adds digits, and that is no change of the bill."""
    return float("{:.15g}".format(value)) if isinstance(value, float) else value


def fingerprint(old):
    lines = [[item.material_type_id, item.slum_id, item.phase, household_list(item.household_numbers), steady(item.quantity),
              item.unit, steady(item.rate), steady(item.tax), steady(item.total)] for item in old.invoiceitems_set.order_by("id")]
    facts = [old.vendor_id, old.invoice_number, str(old.invoice_date), steady(old.total), steady(old.transport_charges),
             steady(old.loading_unloading_charges), steady(old.roundoff), steady(old.final_total), old.paid, old.sponsor_project_id,
             old.challan_number, lines]
    return hashlib.sha256(json.dumps(facts, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def vendor_for(old, report):
    vendor = Vendor.objects.filter(old_vendor=old.vendor).first()
    if vendor is None:
        taxed = old.vendor.invoice_set.filter(invoiceitems__tax__gt=0).exists()
        vendor = Vendor.objects.create(name=old.vendor.name.strip()[:200], city=old.vendor.city, is_active=False,
                                       gst_mode="added" if taxed else "none", old_vendor=old.vendor)
        report.created_vendors.append(vendor.name)
    return vendor


def named_phase(item):
    return material_phase(item.material_type.name, Counter([item.phase] if item.phase else [])) or "p1"


def material_phase_of(item):
    """The phase of an old item that names none: its material's."""
    material = Material.objects.filter(old_material=item.material_type).first()
    return material.phase if material else named_phase(item)


def material_for(item, report):
    material = Material.objects.filter(old_material=item.material_type).first()
    if material is None:
        material = Material.objects.create(
            name=tidy_name(item.material_type.name)[:200], unit=item.unit or "3", is_active=False, phase=named_phase(item),
            display_order=int(item.material_type.display_order or 0), old_material=item.material_type)
        report.created_materials.append(material.name)
    return material


def old_lines(old, report, held, number):
    """Draft-shaped lines of an old bill; unreadable houses are skipped and listed, repeats kept with a reason."""
    from invoices.shifted_bills import came_from_of

    found, came_from = [], came_from_of(old.pk)
    for item in old.invoiceitems_set.select_related("material_type").order_by("id"):
        material = material_for(item, report)
        phase = OLD_PHASES.get(item.phase or "", material.phase)
        quantity = money.to_decimal(item.quantity).quantize(QUANTITY_STEP)
        rate = money.to_decimal(item.rate).quantize(RATE_STEP)
        if quantity < 0 or rate < 0:
            raise bills.Refused(400, "a line has a quantity or rate below 0 (a return?)")
        houses = []
        for value in household_list(item.household_numbers):
            try:
                stored = str(stored_household_number(value))
            except ValueError:
                report.skipped_houses.append({"number": number, "house": str(value), "material": material.name})
                continue
            key = (item.slum_id, house_key(stored), material.id, phase)
            repeat = REPEAT if key in held else ""
            if repeat:
                report.repeats.append({"number": number, "house": stored, "material": material.name})
            held.add(key)
            giver = came_from.get((item.slum_id, house_key(stored), phase), "")
            houses.append({"uuid": "", "number": stored, "quantity": quantity, "qty_source": "copied",
                           "kit_type": "", "avni_vendors": [], "shifted_from": giver, "came_from": [giver] if giver else [], "sponsor": None, "sponsor_project": None,
                           "avni_sponsor": "", "problems": [], "eligible": None, "repeat_reason": repeat})
        tax = money.to_decimal(item.tax)
        figures = money.line([house["quantity"] for house in houses], rate, tax, tax > 0)
        found.append({"material": material, "slum_id": item.slum_id, "phase": phase, "source": "copied",
                      "challan": {"uuid": "", "number": old.challan_number or "", "day": None},
                      "rate": rate,
                      "gst_percent": tax.quantize(money.CENT), "rate_source": "Copied from the old screen",
                      "houses": houses, "figures": figures})
    return found


def reasons_of(old, line_total):
    found = []
    stored = sum(money.to_decimal(item.total) for item in old.invoiceitems_set.all())
    if money.round2(stored) != money.round2(old.total):
        found.append("lines did not add up")
    parts = money.to_decimal(old.total) + money.to_decimal(old.transport_charges) + \
        money.to_decimal(old.loading_unloading_charges) + money.to_decimal(old.roundoff)
    if money.round2(parts) != money.round2(old.final_total):
        found.append("final is not total + charges + round-off")
    if money.round2(stored) != line_total:
        found.append("new rounding" if abs(money.round2(stored) - line_total) <= NEARLY * max(
            1, len(old.invoiceitems_set.all())) else "line totals differ")
    return found


def uneven_copies():
    """Copies whose house shares do not add up to their lines (a house written twice on a line): copied again by themselves."""
    return set(InvoiceLine.objects.filter(invoice__source="copied").order_by().annotate(shared=Sum("houses__share")).exclude(
        shared=F("line_total")).exclude(shared=None).values_list("invoice_id", flat=True))


def touched(invoice):
    return invoice.events.exclude(kind__in=COPY_KINDS + MARK_KINDS).exists()


def date_problem(invoice):
    """Why a payment date given here cannot stay after the old bill changed; "" when it stays."""
    if invoice.payment_date is None:
        return ""
    if invoice.status != "paid":
        return "the bill is no longer paid in the old screen"
    if invoice.bill_total is None or bills.difference(invoice) is not None:
        return "the totals of the changed bill differ"
    return "the bill date changed to a later day" if invoice.payment_date < invoice.bill_date else ""


def write(old, invoice, user, report, held, number, now):
    """Copy one old bill onto invoice (new or untouched); returns the replay row."""
    vendor = vendor_for(old, report)
    lines = old_lines(old, report, held, number)
    transport = max(money.round2(old.transport_charges), money.ZERO)
    figures = money.bill([line["figures"] for line in lines], transport, money.round2(old.loading_unloading_charges),
                         max(money.round2(old.final_total), money.ZERO))
    before = bills.summary(invoice)
    new = invoice is None
    invoice = invoice or Invoice(created_by=user, created_on=now, source="copied")
    if old.invoice_date is None:
        raise bills.Refused(400, "no bill date in the old screen")
    invoice.vendor, invoice.bill_date = vendor, old.invoice_date
    invoice.bill_number = number[:100]
    invoice.status, invoice.is_practice = ("paid" if old.paid else "entered"), False
    invoice.bill_total, invoice.transport, invoice.loading = figures.bill_total, figures.transport, figures.loading
    invoice.subtotal, invoice.gst_total, invoice.system_total, invoice.round_off = (
        figures.subtotal, figures.gst_total, figures.system_total, figures.round_off)
    invoice.old_invoice, invoice.old_id, invoice.old_fingerprint = old, old.pk, fingerprint(old)
    invoice.old_sponsor_project = old.sponsor_project
    invoice.old_figures = {"total": str(old.total), "final_total": str(old.final_total), "roundoff": str(old.roundoff),
                           "lines": [str(item.total) for item in old.invoiceitems_set.order_by("id")]}
    late = old.invoice_date >= challan_from(vendor.city)
    invoice.reasons = {"A2": NO_CHALLAN} if late else {}
    invoice.modified_by, invoice.modified_on = user, now
    invoice.version = 1 if new else invoice.version + 1
    problem, date_before = date_problem(invoice), bills.payment_state(invoice)
    if problem:
        invoice.payment_date = None
    invoice.save()
    problems = bills.write_lines(invoice, {"lines": lines, "figures": figures}, active=True)
    if problems:
        raise bills.Refused(409, problems[0].text, problems)
    InvoiceEvent.objects.create(invoice=invoice, kind="copied" if new else "recopied", user=user, at=now, before=before,
                                after=bills.summary(invoice))
    if problem:
        InvoiceEvent.objects.create(invoice=invoice, kind="payment", user=user, at=now, before=date_before,
                                    after=bills.payment_state(invoice), comment="Removed by the copy: " + problem)
        report.dates_removed.append({"number": number})
    if late:
        report.no_challan.append({"number": number})
    line_total = figures.subtotal + figures.gst_total
    return {"id": old.pk, "number": number, "vendor": vendor.name, "date": old.invoice_date,
            "old_total": money.round2(old.total), "old_final": money.round2(old.final_total),
            "old_round_off": money.round2(old.roundoff), "lines_total": line_total,
            "system_total": figures.system_total, "round_off": figures.round_off,
            "difference": money.round2(old.total) - line_total, "reasons": ", ".join(reasons_of(old, line_total))}


def copy_all(user, apply, today, only=None):
    """Copy every old bill, or the one with the id `only`; with apply False nothing is kept and the report says what would happen."""
    report = Report()
    now = timezone.now()
    with transaction.atomic():
        held = set(InvoiceHouse.objects.filter(is_active=True, repeat_reason="").values_list(
            "slum_id", "household_key", "material_id", "phase"))
        copies = {invoice.old_id: invoice for invoice in Invoice.objects.filter(source="copied").exclude(old_id=None)}
        page_bills = set(Invoice.objects.filter(source="page", is_practice=False).exclude(status="cancelled")
                         .values_list("vendor__old_vendor_id", "bill_key"))
        olds = OldInvoice.objects.select_related("vendor", "vendor__city", "sponsor_project").prefetch_related(
            "invoiceitems_set").order_by("id")
        if only is not None:
            olds = olds.filter(pk=only)
        seen, uneven = set(), uneven_copies()
        for old in olds:
            seen.add(old.pk)
            number = (old.invoice_number or "").strip() or "(no number, old id {})".format(old.pk)
            row = {"id": old.pk, "number": number, "vendor": old.vendor.name.strip(), "date": old.invoice_date, "reasons": ""}
            copy = copies.get(old.pk)
            if copy is None and (old.vendor_id, bill_key(number)) in page_bills:
                report.both_screens.append(row)
                report.rows.append(dict(row, result="entered in both screens: skipped"))
                continue
            if copy is not None and copy.old_fingerprint == fingerprint(old) and (copy.pk not in uneven or touched(copy)):
                report.unchanged.append(row)
                continue
            if copy is not None:
                copy = Invoice.objects.select_for_update().get(pk=copy.pk)
            if copy is not None and touched(copy):
                report.conflicts.append(row)
                report.rows.append(dict(row, result="changed in both screens: not overwritten"))
                continue
            if copy is not None:
                held -= set(InvoiceHouse.objects.filter(line__invoice=copy, is_active=True, repeat_reason="").values_list(
                    "slum_id", "household_key", "material_id", "phase"))
            kept = set(held)
            try:
                with transaction.atomic():
                    written = write(old, copy, user, report, held, number, now)
            except (bills.Refused, IntegrityError) as problem:
                held.clear()
                held.update(kept)
                why = problem.message if isinstance(problem, bills.Refused) else "same bill number as another bill of this vendor"
                report.failed.append(dict(row, why=why))
                report.rows.append(dict(row, result="not copied: " + why))
                continue
            (report.updated if copy else report.copied).append(written)
            report.rows.append(dict(written, result="copied again" if copy else "copied"))
        for old_id, copy in copies.items():
            if only is None and old_id not in seen and copy.status != "cancelled":
                report.deleted_in_old.append({"id": old_id, "number": copy.bill_number, "vendor": copy.vendor.name})
        if not apply:
            transaction.set_rollback(True)
    return report


def copy_when_saved(old, user):
    """Copies a bill just saved in the old screen, so that its challans leave the new page at once. The morning copy makes
    good what fails here; the old screen's save never does."""
    from invoices import switch

    def copy():
        try:
            if switch.mode_for(old.vendor.city) in (TRIAL, BOTH):
                report = copy_all(user, apply=True, today=timezone.localdate(), only=old.pk)
                for row in report.failed + report.conflicts:
                    logger.warning("Old bill %s not copied when saved: %s", row["number"], row.get("why", "changed in both screens"))
        except Exception:  # noqa: BLE001 - see above
            logger.exception("Old bill %s not copied when saved", old.pk)

    transaction.on_commit(copy)


def write_report(report, path):
    book = openpyxl.Workbook()
    summary = book.active
    summary.title = "Summary"
    for text in summary_lines(report):
        summary.append([text])
    sheet = book.create_sheet("Bills")
    columns = ("id", "number", "vendor", "date", "result", "old_total", "old_final", "old_round_off", "lines_total",
               "system_total", "round_off", "difference", "reasons")
    sheet.append(list(columns))
    for row in report.rows:
        sheet.append([str(row.get(column, "")) if column not in ("date",) else row.get(column) for column in columns])
    skipped = book.create_sheet("Skipped houses")
    skipped.append(["bill", "house", "material", "why"])
    for row in report.skipped_houses:
        skipped.append([row["number"], row["house"], row["material"], "not a house number"])
    for row in report.repeats:
        skipped.append([row["number"], row["house"], row["material"], "billed before: kept, marked as a repeat"])
    conflicts = book.create_sheet("Conflicts")
    conflicts.append(["what", "id", "bill", "vendor"])
    for what, rows in (("changed in both screens", report.conflicts), ("entered in both screens", report.both_screens),
                       ("deleted in the old screen", report.deleted_in_old), ("not copied", report.failed)):
        for row in rows:
            conflicts.append([what, row["id"], row["number"], row["vendor"]])
    book.save(path)


def summary_lines(report):
    return [
        "Old bills copied: {}, copied again after a change: {}, unchanged: {}".format(
            len(report.copied), len(report.updated), len(report.unchanged)),
        "Changed in both screens (not overwritten): {}".format(len(report.conflicts)),
        "Entered in both screens (skipped): {}".format(len(report.both_screens)),
        "Deleted in the old screen (kept here): {}".format(len(report.deleted_in_old)),
        "Not copied (see the Conflicts sheet): {}".format(len(report.failed)),
        "Dated on or after the challan day, no challan: {}".format(len(report.no_challan)),
        "Unreadable house numbers skipped: {}; houses billed before, kept as repeats: {}".format(
            len(report.skipped_houses), len(report.repeats)),
        "Vendors created: {}; materials created: {}".format(len(report.created_vendors), len(report.created_materials)),
    ] + (["Payment dates removed because the old bill changed: {}".format(
        ", ".join(row["number"] for row in report.dates_removed))] if report.dates_removed else [])
