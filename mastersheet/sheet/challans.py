"""Challans from the Material Delivery Register, matched to households and to invoices."""

from collections import defaultdict

from django.conf import settings

from mastersheet.models import InvoiceItems, household_list
from mastersheet.sheet import visits
from mastersheet.sheet.legacy import normalize_household_number
from survey.models import Record

PHASES = ("p1", "p2", "st", "p3")
PHASE_NAMES = {"p1": "Phase 1", "p2": "Phase 2", "st": "Septic tank", "p3": "Phase 3 (door)"}
REGISTER_PHASES = {"Phase 1": "p1", "Phase 2": "p2", "Septic tank": "st", "Phase 3 (door)": "p3"}
INVOICE_PHASES = {"1": "p1", "2": "p2", "3": "p3"}
COMMENTS = "Material delivery comments"
QUESTIONS = ("First name", "Delivery date", "Material phase", "Households served", "Challan photo", COMMENTS)


def houses_of_subjects(uuids):
    """{subject uuid: normalised household number} for household registrations."""
    rows = Record.objects.filter(
        kind="subject", external_id__in=list(uuids), subject_type__in=visits.HOUSEHOLD_TYPES
    ).values_list("external_id", "household_number")
    return {uuid: normalize_household_number(number) for uuid, number in rows if number}


def register(slum_id):
    """One dict per delivery recorded in the slum, newest first."""
    records = visits.live(slum_id, kind="subject", subject_type=visits.DELIVERY_REGISTER)
    found = visits.answers([row["id"] for row in records], QUESTIONS)
    served = {uuid for row in records for uuid in found[row["id"]].get("Households served", [])}
    houses = houses_of_subjects(served)
    deliveries = []
    for row in records:
        answers = found[row["id"]]
        phase = REGISTER_PHASES.get(visits.first(answers.get("Material phase", [])))
        deliveries.append({
            "id": row["id"],
            "uuid": row["external_id"],
            "date": visits.first(answers.get("Delivery date", [])) or visits.visit_day(row["record_datetime"]),
            "phase": phase,
            "phase_name": PHASE_NAMES.get(phase, "Not given"),
            "houses": sorted({houses[uuid] for uuid in answers.get("Households served", []) if uuid in houses}),
            "unmatched": len([uuid for uuid in answers.get("Households served", []) if uuid not in houses]),
            "photos": len(answers.get("Challan photo", [])),
            "number": str(visits.first(answers.get("First name", [])) or ""),
            "comment": visits.first(answers.get(COMMENTS, [])) or "",
        })
    return sorted(deliveries, key=lambda item: (item["date"] is None, item["date"]), reverse=True)


def by_house_phase(deliveries):
    """{(house, phase): [delivery, ...]}."""
    index = defaultdict(list)
    for delivery in deliveries:
        for house in delivery["houses"]:
            index[(house, delivery["phase"])].append(delivery)
    return index


def invoice_lines(slum_id):
    """{(house, phase): [line, ...]} from InvoiceItems; each household carries its share of the line total."""
    if settings.INVOICES_READ_NEW:
        from invoices import billed

        return billed.lines_for_slum(slum_id)
    index = defaultdict(list)
    items = InvoiceItems.objects.filter(slum_id=slum_id).select_related("invoice", "invoice__vendor", "material_type")
    for item in items:
        houses = [normalize_household_number(h) for h in household_list(item.household_numbers)]
        phase = INVOICE_PHASES.get(item.phase)
        share = round(item.total / len(houses), 2) if houses else 0
        for house in houses:
            index[(house, phase)].append({
                "invoice_id": item.invoice_id,
                "invoice": item.invoice.invoice_number or "",
                "challan": item.invoice.challan_number or "",
                "date": item.invoice.invoice_date,
                "vendor": item.invoice.vendor.name,
                "material": item.material_type.name,
                "amount": share,
                "paid": item.invoice.paid,
            })
    return index


def matched_invoices(delivery, lines):
    """Invoice numbers whose lines cover this delivery's slum, phase and households."""
    numbers = set()
    for house in delivery["houses"]:
        numbers.update(line["invoice"] for line in lines.get((house, delivery["phase"]), []))
    return sorted(number for number in numbers if number)
