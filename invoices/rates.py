"""Rate-card and kit rows. A rate is used on bills at once and can be corrected until the vendor's card is locked as
Version 1, 2…; locked rates and kits change only by a new row from a day."""

import datetime
import hashlib
import re
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction

from invoices import bills, money
from invoices.models import KitItem, Material, RateVersion, Vendor, VendorRate
from invoices.seeding import GST_RATES
from invoices.setup import log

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


def day_text(value):
    return value.strftime("%d-%b-%Y")


def rate_text(row):
    if row.stops:
        return "stopped from {}".format(day_text(row.valid_from))
    return "{} + {:f}% GST from {}".format(money.rate_text(row.rate), row.gst_percent.normalize(), day_text(row.valid_from))


def rate_values(vendor, values):
    """(rate, GST %, start day) as typed. Give the rate, or the price including GST (worked back to 4 decimals)."""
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
    return rate, gst, day(values.get("valid_from"))


def check_keeper(user, vendor):
    if not bills.can_bill(user, vendor.city):
        raise bills.Refused(403, "You do not keep rate cards for this vendor's city")


def hold_card(vendor):
    """One change of a vendor's rates at a time."""
    Vendor.objects.select_for_update().get(pk=vendor.pk)


def open_rows(vendor):
    return VendorRate.objects.filter(vendor=vendor, version__isnull=True).order_by("valid_from", "id")


@transaction.atomic
def put_rate(user, vendor, material, rate, gst, since, source="typed", based_on=None):
    """The material's rate from a day: replaces the one not locked yet of the same day, else a new row."""
    hold_card(vendor)
    row = open_rows(vendor).filter(material=material, valid_from=since).last()
    before = rate_text(row) if row else None
    row = row or VendorRate(vendor=vendor, material=material, valid_from=since)
    row.rate, row.gst_percent, row.stops = rate, gst, False
    row.source, row.based_on, row.created_by = source, based_on, user
    row.save()
    if before is not None:
        log(user, "rate", vendor, {material.name: before}, {material.name: rate_text(row)})
    return row


def add_rate(user, vendor, values):
    """A rate-card row from the form or the Excel file."""
    check_keeper(user, vendor)
    material = material_of(values)
    if material is None:
        raise bills.Refused(400, "Pick a material")
    return put_rate(user, vendor, material, *rate_values(vendor, values))


def open_row(vendor, values):
    from invoices.access import as_id

    row = VendorRate.objects.filter(pk=as_id(values.get("row")) or 0, vendor=vendor).select_related("material", "version").first()
    if row is None:
        raise bills.Refused(400, "This rate is no longer there. Open the page again")
    if row.version is not None:
        raise bills.Refused(409, "This rate is locked in Version {}. Use Change rate: it goes into the next version".format(
            row.version.number))
    return row


@transaction.atomic
def edit_rate(user, vendor, values):
    """Corrects a rate that is not locked: the rate, GST % or start day, older days too."""
    check_keeper(user, vendor)
    hold_card(vendor)
    row = open_row(vendor, values)
    if row.stops:
        raise bills.Refused(400, "Remove the stop instead")
    rate, gst, since = rate_values(vendor, values)
    if since != row.valid_from and open_rows(vendor).filter(material=row.material, valid_from=since).exists():
        raise bills.Refused(409, "{} already has a rate from {}: edit or remove that one".format(row.material.name, day_text(since)))
    before = rate_text(row)
    if (rate, gst) != (row.rate, row.gst_percent):
        row.source, row.based_on = "typed", None
    row.rate, row.gst_percent, row.valid_from, row.created_by = rate, gst, since, user
    row.save()
    log(user, "rate", vendor, {row.material.name: before}, {row.material.name: rate_text(row)})
    return row


@transaction.atomic
def remove_rate(user, vendor, values):
    """Takes out a rate (or a stop) that is not locked."""
    check_keeper(user, vendor)
    hold_card(vendor)
    row = open_row(vendor, values)
    for later in open_rows(vendor).filter(based_on=row):
        later.based_on = None
        later.save()
    log(user, "rate", vendor, {row.material.name: rate_text(row)}, {row.material.name: "removed"})
    row.delete()
    return row


def open_stamp(vendor):
    """Changes with any rate that is not locked, so that Lock takes exactly what was on the page."""
    text = repr(list(open_rows(vendor).values_list("id", "rate", "gst_percent", "valid_from", "stops")))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


@transaction.atomic
def lock_card(user, vendor, seen):
    """Every rate not locked yet becomes the vendor's next version of the whole card."""
    check_keeper(user, vendor)
    hold_card(vendor)
    rows = list(open_rows(vendor))
    if not rows:
        raise bills.Refused(409, "Every rate is locked already")
    if seen != open_stamp(vendor):
        raise bills.Refused(409, "The rates changed since you opened the page. Check them and lock again")
    last = RateVersion.objects.filter(vendor=vendor).order_by("-number").first()
    version = RateVersion.objects.create(vendor=vendor, number=last.number + 1 if last else 1, locked_by=user)
    for row in rows:
        row.version = version
        row.save()
    log(user, "rate", vendor, {"Rate card": ""}, {"Rate card": "Version {} locked, {} rate{}".format(
        version.number, len(rows), "" if len(rows) == 1 else "s")})
    return version


def next_row(row):
    """The row that takes over from this one, or None."""
    return VendorRate.objects.filter(vendor=row.vendor, material=row.material, valid_from__gt=row.valid_from).order_by(
        "valid_from", "-id").first()


def card_versions(vendor):
    """[{version, added, rows}], newest first: the card as it stood at each version, the rows added by it marked new."""
    rows = list(VendorRate.objects.filter(vendor=vendor, version__isnull=False).select_related("material", "version")
                .order_by("valid_from", "id"))
    found = []
    for version in RateVersion.objects.filter(vendor=vendor).select_related("locked_by").order_by("-number"):
        latest = {row.material_id: row.pk for row in rows if row.version.number <= version.number}
        shown = [{"row": row, "new": row.version_id == version.pk} for row in rows
                 if row.version_id == version.pk or latest.get(row.material_id) == row.pk]
        shown.sort(key=lambda entry: (entry["row"].material.phase, entry["row"].material.display_order,
                                      entry["row"].material.name, entry["row"].valid_from, entry["row"].pk))
        found.append({"version": version, "added": sum(1 for entry in shown if entry["new"]), "rows": shown})
    return found


def add_kit(user, city, values):
    """A kit row: quantity per house of an item AVNI does not count; 0 takes the item out from that day."""
    if not bills.can_bill(user, city):
        raise bills.Refused(403, "You do not keep kits for this city")
    kit_type, phase = str(values.get("kit_type") or ""), str(values.get("phase") or "")
    if kit_type not in ("A", "B", "C", "D") or phase not in ("p1", "p2", "st", "p3"):
        raise bills.Refused(400, "Pick a case and a phase")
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
    """Every material the vendor has rows for: its rates by start day, the one in use today, the ones still to come, and
    whether it is stopped. number is the card version a rate is locked in (None: not locked). Change is the % from the
    rate before, rounded to 0.1."""
    rows = defaultdict(list)
    for row in VendorRate.objects.filter(vendor=vendor).select_related(
            "material", "created_by", "version", "based_on__version").order_by("valid_from", "id"):
        rows[row.material].append(row)
    found = []
    for material, items in rows.items():
        entries, previous = [], None
        for row in items:
            entry = {"row": row, "stop": row.stops, "number": row.version.number if row.version else None,
                     "later": row.valid_from > today}
            entries.append(entry)
            if row.stops:
                continue
            change = None
            if previous is not None and previous.rate:
                change = ((row.rate - previous.rate) / previous.rate * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            base = row.based_on
            entry.update(change=change, big=change is not None and abs(change) >= BIG_CHANGE, previous=previous,
                         same_as=base.version.number if base is not None and base.version else None)
            previous = row
        started = [entry for entry in entries if not entry["later"]]
        current = started[-1] if started else None
        for entry in entries:
            entry["current"] = entry is current
        later = [entry for entry in entries if entry["later"]]
        state = "stopped" if current is not None and current["stop"] else ("in_use" if current is not None else "later")
        last_rate = next((entry for entry in reversed(started) if not entry["stop"]), None)
        found.append({"material": material, "state": state, "current": current, "later": later, "last_rate": last_rate,
                      "entries": list(reversed(entries))})
    return sorted(found, key=lambda item: (item["material"].phase, item["material"].display_order, item["material"].name))
