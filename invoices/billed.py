"""What the mastersheet reads about bills, from the new tables: used when settings.INVOICES_READ_NEW is on.
Only entered and paid bills count; drafts, practice and cancelled bills do not."""

from collections import defaultdict

from invoices.models import InvoiceHouse, Material
from mastersheet.models import MaterialType
from mastersheet.sheet.legacy import normalize_household_number

OLD_PHASE_CODES = {"p1": "1", "p2": "2", "st": "1", "p3": "3"}


def counted_houses(slum_id):
    return InvoiceHouse.objects.filter(
        slum_id=slum_id, is_active=True, line__invoice__status__in=("entered", "paid"), line__invoice__is_practice=False,
    ).select_related("line__invoice__vendor", "line__material__old_material")


def material_name(material):
    """The name the mastersheet columns use: the old material's, so old and new bills share a column."""
    return material.old_material.name if material.old_material_id else material.name


def lines_for_slum(slum_id):
    """{(house, phase): [line, ...]}, the shape of mastersheet.sheet.challans.invoice_lines, with exact shares."""
    index = defaultdict(list)
    for house in counted_houses(slum_id):
        line, invoice = house.line, house.line.invoice
        index[(normalize_household_number(house.household_number), house.phase)].append({
            "invoice_id": invoice.id, "line_id": line.id, "invoice": invoice.bill_number,
            "challan": line.challan_number or "", "date": invoice.bill_date, "vendor": invoice.vendor.name,
            "material": material_name(line.material), "amount": float(house.share), "paid": invoice.status == "paid",
        })
    return dict(index)


def phase_households(slum_id):
    """[(old phase code "1"/"2"/"3", [house numbers])] per line, as the old InvoiceItems (phase, household_numbers)."""
    found = defaultdict(list)
    for house in counted_houses(slum_id):
        found[(house.line_id, OLD_PHASE_CODES[house.phase])].append(house.household_number)
    return [(code, houses) for (line_id, code), houses in found.items()]


def numbers_by_material(slum_id):
    """{(house, material name): (bill number, bill id)} for the old sheet's invoice columns."""
    return {(normalize_household_number(house.household_number), material_name(house.line.material)):
            (house.line.invoice.bill_number, house.line.invoice.id)
            for house in sorted(counted_houses(slum_id), key=is_extra, reverse=True)}


def is_extra(house):
    """An extra delivery's row: the sheet's column keeps the bill of the normal material when both are billed."""
    return bool((house.verified_at_save or {}).get("extra"))


def material_names():
    """Column names: the old materials shown in the sheet, then new materials that have no old one."""
    names = list(MaterialType.objects.filter(display_flag=True).order_by("display_order").values_list("name", flat=True))
    names += [name for name in Material.objects.filter(is_active=True, old_material__isnull=True).values_list("name", flat=True)
              if name not in names]
    return [str(name) for name in names]
