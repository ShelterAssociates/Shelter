"""New rate-card and kit rows: never a change to an old row, always a new one from a day."""

import datetime
import re
from decimal import ROUND_HALF_UP, Decimal

from invoices import bills
from invoices.models import KitItem, Material, VendorRate
from invoices.seeding import GST_RATES

RATE_STEP, QUANTITY_STEP = Decimal("0.0001"), Decimal("0.001")


PLAIN = re.compile(r"^\d{1,10}(\.\d+)?$")


def number(value, name, digits=9):
    """A plain number with at most `digits` digits before the point; no exponent, sign or NaN."""
    text = str(value or "").strip().replace(",", "")
    if not PLAIN.match(text) or len(text.split(".")[0]) > digits:
        raise bills.Refused(400, "{} must be a number of 0 or more, below {}".format(name, 10 ** digits))
    return Decimal(text)


def material_of(values):
    from invoices.access import as_id

    return Material.objects.filter(pk=as_id(values.get("material")) or 0, is_active=True).first()


def day(value):
    try:
        return datetime.datetime.strptime(str(value or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        raise bills.Refused(400, "From must be a date")


def add_rate(user, vendor, values):
    """A rate-card row. Give the rate, or the price including GST (worked back to the rate, 4 decimals)."""
    if not bills.can_bill(user, vendor.city):
        raise bills.Refused(403, "You do not keep rate cards for this vendor's city")
    material = material_of(values)
    if material is None:
        raise bills.Refused(400, "Pick a material")
    gst = number(values.get("gst_percent"), "GST %")
    if gst not in GST_RATES:
        raise bills.Refused(400, "GST % must be one of {}".format(", ".join(str(rate) for rate in GST_RATES)))
    if vendor.gst_mode == "none" and gst:
        raise bills.Refused(400, "{} is set to No GST added; its GST % is 0".format(vendor.name))
    if str(values.get("price_with_gst") or "").strip() and str(values.get("rate") or "").strip():
        raise bills.Refused(400, "Type the rate or the price including GST, not both")
    if str(values.get("price_with_gst") or "").strip():
        price = number(values.get("price_with_gst"), "Price including GST", digits=10)
        rate = (price / (1 + gst / 100)).quantize(RATE_STEP, rounding=ROUND_HALF_UP)
    else:
        rate = number(values.get("rate"), "Rate", digits=10)
    if rate <= 0 or rate != rate.quantize(RATE_STEP):
        raise bills.Refused(400, "Rate must be above 0, with at most 4 decimals")
    return VendorRate.objects.create(vendor=vendor, material=material, rate=rate, gst_percent=gst,
                                     valid_from=day(values.get("valid_from")), created_by=user, source="typed")


def add_kit(user, city, values):
    """A kit row: quantity per house of an item AVNI does not count; 0 takes the item out from that day."""
    if not bills.can_bill(user, city):
        raise bills.Refused(403, "You do not keep kits for this city")
    kit_type, phase = str(values.get("kit_type") or ""), str(values.get("phase") or "")
    if kit_type not in ("A", "B", "C", "D") or phase not in ("p1", "p2", "st", "p3"):
        raise bills.Refused(400, "Pick a kit type and a phase")
    material = material_of(values)
    if material is None or material.phase != phase:
        raise bills.Refused(400, "Pick a material of this phase")
    quantity = number(values.get("qty_per_house"), "Quantity per house")
    if quantity != quantity.quantize(QUANTITY_STEP):
        raise bills.Refused(400, "Quantity per house has at most 3 decimals")
    return KitItem.objects.create(city=city, kit_type=kit_type, phase=phase, material=material, qty_per_house=quantity,
                                  valid_from=day(values.get("valid_from")), created_by=user)


BIG_CHANGE = Decimal("10")


def versions(vendor, today):
    """Every material the vendor has rows for: its versions (v1, v2… by start day), the one in use today, the ones still
    to come, and whether it is stopped. Change is the % from the version before, rounded to 0.1."""
    from collections import defaultdict

    rows = defaultdict(list)
    for row in VendorRate.objects.filter(vendor=vendor).select_related("material", "created_by").order_by("valid_from", "id"):
        rows[row.material].append(row)
    found = []
    for material, items in rows.items():
        entries, numbers, previous = [], {}, None
        for row in items:
            if row.stops:
                entries.append({"row": row, "stop": True})
                continue
            numbers[row.id] = len(numbers) + 1
            change = None
            if previous is not None and previous.rate:
                change = ((row.rate - previous.rate) / previous.rate * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            entries.append({"row": row, "stop": False, "number": numbers[row.id], "change": change,
                            "big": change is not None and abs(change) >= BIG_CHANGE, "same_as": numbers.get(row.based_on_id),
                            "previous": numbers.get(previous.id) if previous is not None else None})
            previous = row
        started = [entry for entry in entries if entry["row"].valid_from <= today]
        current = started[-1] if started else None
        for entry in entries:
            entry["current"] = entry is current
        later = [entry for entry in entries if entry["row"].valid_from > today]
        state = "stopped" if current is not None and current["stop"] else ("in_use" if current is not None else "later")
        last_rate = next((entry for entry in reversed(started) if not entry["stop"]), None)
        found.append({"material": material, "state": state, "current": current, "later": later, "last_rate": last_rate,
                      "versions": list(reversed([entry for entry in entries if not entry["stop"]])), "entries": list(reversed(entries))})
    return sorted(found, key=lambda item: (item["material"].phase, item["material"].display_order, item["material"].name))
