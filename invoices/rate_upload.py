"""A vendor's rates from an Excel file: the format to download (filled with the rates in use), reading and checking an
upload row by row, and saving it as new rates (and new materials) in one go."""

import datetime
import io
from decimal import ROUND_HALF_UP, Decimal

import openpyxl
from django.db import transaction
from openpyxl.styles import Font, PatternFill

from invoices import bills, rates, setup
from invoices.models import PHASES, Material, VendorRate, plain
from invoices.seeding import GST_RATES
from mastersheet.models import UNITS

SHEET = "Rates"
COLUMNS = ("Material", "Phase", "Unit", "Rate before GST", "Price with GST", "GST %", "From")
MAX_ROWS = 500
PHASE_WORDS = dict([(label.lower(), key) for key, label in PHASES] + [(key, key) for key, label in PHASES] + [
    ("phase 1", "p1"), ("phase 2", "p2"), ("phase 3", "p3"), ("door", "p3"), ("septic", "st"), ("1", "p1"), ("2", "p2"),
    ("3", "p3")])
UNIT_WORDS = dict([(label.lower(), key) for key, label in UNITS] + [("nos", "3"), ("bag", "2"), ("tempo", "1")])
READ_ME = (
    ("What this file is", "The rates of one vendor. Each row is a material and its rate. Saving adds each new or changed "
                          "rate from its day. The rates can be used at once and corrected until you lock the card on the page."),
    ("Material", "The name as in the sheet Materials. A name that is not there is added as a new material: then give its "
                 "Phase and Unit."),
    ("Phase", "Phase 1, Phase 2, Septic tank or Phase 3."),
    ("Unit", "Nos, Bags or Tempo/Piago. Needed only for a new material."),
    ("Rate before GST / Price with GST", "Give one of the two. From the price with GST the rate before GST is worked out."),
    ("GST %", "One of " + ", ".join(str(rate) for rate in GST_RATES) + ". 0 for a vendor with No GST added."),
    ("From", "The day the rate starts (DD-MM-YYYY), older days too. Blank: today."),
    ("Rows you leave as they are", "Show as No change and are not saved again. Delete rows you do not want to touch."),
)


def phase_label(key):
    return dict(PHASES).get(key, key)


def unit_label(key):
    return dict(UNITS).get(key, key)


def template(vendor, today):
    """(file name, bytes) of the format, filled with the vendor's rates in use today."""
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = SHEET
    sheet.append(list(COLUMNS))
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="DCE6F0")
    for item in rates.versions(vendor, today):
        current = item["current"]
        if item["state"] == "in_use":
            sheet.append([item["material"].name, phase_label(item["material"].phase), unit_label(item["material"].unit),
                          float(current["row"].rate), None, float(current["row"].gst_percent), None])
    for column, width in zip("ABCDEFG", (40, 14, 14, 16, 16, 8, 14)):
        sheet.column_dimensions[column].width = width
    notes = book.create_sheet("Read me")
    notes.append(["Column", "What to write"])
    for row in READ_ME:
        notes.append(list(row))
    notes.column_dimensions["A"].width, notes.column_dimensions["B"].width = 32, 110
    materials = book.create_sheet("Materials")
    materials.append(["Material", "Phase", "Unit"])
    for material in Material.objects.filter(is_active=True).order_by("phase", "display_order", "name"):
        materials.append([material.name, phase_label(material.phase), unit_label(material.unit)])
    materials.column_dimensions["A"].width = 40
    data = io.BytesIO()
    book.save(data)
    name = "rates-format-{}-{}.xlsx".format("".join(ch if ch.isalnum() else "-" for ch in vendor.name.lower()).strip("-")[:40],
                                     today.isoformat())
    return name, data.getvalue()


def cell_text(value):
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    return " ".join(plain(str(value)).split())


def read(upload):
    """[{row, material, phase, unit, rate, price, gst, from}] as text; refuses a file that is not this format."""
    try:
        book = openpyxl.load_workbook(upload, read_only=True, data_only=True)
    except Exception:
        raise bills.Refused(400, "This file cannot be read as an Excel workbook (.xlsx).")
    sheet = book[SHEET] if SHEET in book.sheetnames else book.worksheets[0]
    rows = sheet.iter_rows(values_only=True)
    header = [cell_text(cell).lower() for cell in next(rows, ())]
    wanted = [column.lower() for column in COLUMNS]
    missing = [column for column, name in zip(COLUMNS, wanted) if name not in header]
    if missing:
        raise bills.Refused(400, "The sheet {} has no column {}. Download the format and fill it in.".format(SHEET, ", ".join(missing)))
    where = {name: header.index(name) for name in wanted}
    found = []
    for number, values in enumerate(rows, start=2):
        values = list(values) + [None] * len(header)
        texts = {key: cell_text(values[where[name]]) for key, name in zip(
            ("material", "phase", "unit", "rate", "price", "gst", "from"), wanted)}
        if not any(texts.values()):
            continue
        if len(found) >= MAX_ROWS:
            raise bills.Refused(400, "At most {} rows in one file.".format(MAX_ROWS))
        found.append(dict(texts, row=number))
    if not found:
        raise bills.Refused(400, "The sheet {} has no rows to save.".format(SHEET))
    return found


def day_of(text, today):
    if not text:
        return today
    for pattern in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y"):
        try:
            return datetime.datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    raise bills.Refused(400, "From '{}' is not a date (DD-MM-YYYY)".format(text))


def check(vendor, rows, today):
    """One plan entry per row: what saving would do, or the problem that stops the whole file."""
    plan, seen = [], {}
    for row in rows:
        entry = {"row": row["row"], "name": row["material"], "problem": "", "action": "", "material": None, "new": None}
        try:
            entry.update(plan_row(vendor, row, today))
        except bills.Refused as problem:
            entry["problem"] = problem.message
        key = (entry["material"].pk if entry["material"] else row["material"].lower(), entry.get("since"))
        if not entry["problem"] and key in seen:
            entry["problem"] = "Same material and day as row {}".format(seen[key])
        seen.setdefault(key, row["row"])
        plan.append(entry)
    return plan


def until(vendor, material, since):
    """The last day the rate counts when another one starts later, else None."""
    after = rates.next_row(VendorRate(vendor=vendor, material=material, valid_from=since))
    return after.valid_from - datetime.timedelta(days=1) if after else None


def plan_row(vendor, row, today):
    name = row["material"]
    if not name or len(name) > 200:
        raise bills.Refused(400, "Write the material")
    phase = PHASE_WORDS.get(row["phase"].lower()) if row["phase"] else None
    if row["phase"] and phase is None:
        raise bills.Refused(400, "Phase '{}': write Phase 1, Phase 2, Septic tank or Phase 3".format(row["phase"]))
    matches = Material.objects.filter(name__iexact=name, is_active=True)
    if phase:
        matches = matches.filter(phase=phase)
    matches = list(matches) or list(Material.objects.filter(old_material__name__iexact=name, is_active=True)
                                     .filter(**({"phase": phase} if phase else {})))
    if len(matches) > 1:
        raise bills.Refused(400, "Two materials are named {}: give the phase".format(name))
    material, new = (matches[0] if matches else None), None
    if material is None:
        if Material.objects.filter(name__iexact=name, is_active=False).exists():
            raise bills.Refused(400, "{} is switched off under Materials: switch it on there first".format(name))
        unit = UNIT_WORDS.get(row["unit"].lower()) if row["unit"] else None
        if not phase or not unit:
            raise bills.Refused(400, "{} is not in Materials: give its Phase and Unit to add it".format(name))
        new = {"name": " ".join(name.split()), "phase": phase, "unit": unit, "display_order": "0"}
    gst_text = row["gst"] or ("0" if vendor.gst_mode == "none" else "")
    if not gst_text:
        raise bills.Refused(400, "Write the GST %")
    gst = rates.number(gst_text, "GST %")
    if gst not in GST_RATES:
        raise bills.Refused(400, "GST % must be one of {}".format(", ".join(str(rate) for rate in GST_RATES)))
    if vendor.gst_mode == "none" and gst:
        raise bills.Refused(400, "{} is set to No GST added; its GST % is 0".format(vendor.name))
    if bool(row["rate"]) == bool(row["price"]):
        raise bills.Refused(400, "Give the rate before GST or the price with GST (one of the two)")
    if row["price"]:
        price = rates.number(row["price"], "Price with GST", digits=10)
        rate = (price / (1 + gst / 100)).quantize(rates.RATE_STEP, rounding=ROUND_HALF_UP)
    else:
        rate = rates.number(row["rate"], "Rate", digits=10)
    if rate <= 0 or rate != rate.quantize(rates.RATE_STEP):
        raise bills.Refused(400, "Rate must be above 0, with at most 4 decimals")
    since = day_of(row["from"], today)
    found = {"material": material, "new": new, "rate": rate, "gst": gst, "since": since,
             "phase_name": phase_label(new["phase"] if new else material.phase), "row_values": {
        "rate": row["rate"], "price_with_gst": row["price"], "gst_percent": str(gst), "valid_from": since.isoformat()}}
    if material is None:
        return dict(found, action="new_material", change=None)
    earlier = [item for item in VendorRate.objects.filter(vendor=vendor, material=material, valid_from__lte=since)
               .order_by("valid_from", "id")]
    latest = earlier[-1] if earlier else None
    if latest is not None and not latest.stops and latest.rate == rate and latest.gst_percent == gst:
        return dict(found, action="same", change=None)
    previous = next((item for item in reversed(earlier) if not item.stops), None)
    change = None
    if previous is not None and previous.rate:
        change = ((rate - previous.rate) / previous.rate * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return dict(found, action="new_rate" if previous is None else "change", change=change,
                until=until(vendor, material, since), big=change is not None and abs(change) >= rates.BIG_CHANGE)


def save(user, vendor, rows, today):
    """Checks the rows again and saves them all, or nothing when one row has a problem; (added, unchanged)."""
    if not bills.can_bill(user, vendor.city):
        raise bills.Refused(403, "You do not keep rates for this vendor's city")
    with transaction.atomic():
        plan = check(vendor, rows, today)
        problems = [entry for entry in plan if entry["problem"]]
        if problems:
            raise bills.Refused(409, "Row {}: {}".format(problems[0]["row"], problems[0]["problem"]))
        added, made = 0, {}
        for entry in plan:
            if entry["action"] == "same":
                continue
            material = entry["material"]
            if material is None:
                key = (entry["new"]["name"].lower(), entry["new"]["phase"])
                material = made.get(key) or setup.add_material(user, entry["new"])
                made[key] = material
            rates.add_rate(user, vendor, dict(entry["row_values"], material=str(material.pk)))
            added += 1
    return added, sum(1 for entry in plan if entry["action"] == "same")
