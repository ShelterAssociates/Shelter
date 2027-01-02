"""The vendor desk: one card per vendor of a city, saying what is ready to bill, waiting, or nothing."""

import hashlib
from decimal import Decimal

from django.core.cache import caches
from django.db.models import Count, Max

from invoices import compose, extra
from invoices.models import ChangeRequest, Invoice, KitItem, SetupChange, Vendor, VendorRate
from verification.models import Event, Gap, LevelChange
from verification.services.scope import setting_for


def stamp(city, day):
    """What the cards depend on that changes in this app: any change gives a new cache key."""
    bills = Invoice.objects.aggregate(changed=Max("modified_on"), count=Count("id"))
    setting = setting_for(city.id)
    parts = "{}:{}:{}:{}:{}:{}:{}:{}:{}:{}:{}:{}".format(
        city.id, day.isoformat(), bills["changed"], bills["count"], Event.objects.aggregate(last=Max("id"))["last"],
        VendorRate.objects.aggregate(last=Max("id"))["last"], KitItem.objects.aggregate(last=Max("id"))["last"],
        ChangeRequest.objects.aggregate(last=Max("answered_on"))["last"], SetupChange.objects.aggregate(last=Max("id"))["last"],
        setting.updated_on if setting else "", Gap.objects.aggregate(last=Max("closed_on"))["last"],
        LevelChange.objects.aggregate(last=Max("id"))["last"])
    return "invoices-cards-" + hashlib.sha1(parts.encode("utf-8")).hexdigest()


def cards(city, day):
    """The cards of a city, kept a minute by each worker (see CACHES["invoices"])."""
    key = stamp(city, day)
    found = caches["invoices"].get(key)
    if found is None:
        found = build_cards(city, day)
        caches["invoices"].set(key, found)
    return found


def build_cards(city, day):
    """[card], ready vendors first (most houses), then waiting, then the rest of the city's vendors."""
    picture = compose.Picture(city, day)
    named = {vendor_id for slum_id in picture.challan_slums() for house in picture.slum(slum_id)["houses"].values()
             for vendor_id in extra.vendor_ids(house)}
    vendors = Vendor.objects.filter(is_active=True, city=city) | Vendor.objects.filter(pk__in=named, city=city)
    off = "off"
    last = {}
    for vendor_id, day_billed in Invoice.objects.filter(vendor__city=city, is_practice=False).exclude(
            status="cancelled").order_by("vendor_id", "-bill_date").values_list("vendor_id", "bill_date"):
        last.setdefault(vendor_id, day_billed)
    found = []
    for vendor in vendors.distinct():
        if not vendor.is_active:
            found.append({"vendor": vendor, "state": off, "houses_ready": 0, "challans_ready": 0, "challans_waiting": 0, "needs_rates": 0, "checks_waiting": 0,
                          "expected": Decimal("0.00"), "waiting_houses": 0, "last_bill": last.get(vendor.id), "groups": [],
                          "house_ids": set()})
            continue
        groups = compose.ready(city, vendor, day, picture) if vendor.id in named else []
        ready = [group for group in groups if group["state"] == "ready"]
        houses = {house["uuid"] for group in ready for line in group["lines"] for house in line["houses"]}
        found.append({
            "vendor": vendor, "state": "ready" if ready else ("waiting" if groups else "none"),
            "houses_ready": len(houses), "challans_ready": len(ready), "challans_waiting": len(groups) - len(ready),
            "expected": sum((line["figures"].line_total for group in ready for line in group["lines"]), Decimal("0.00")),
            "waiting_houses": len({entry["uuid"] for group in groups if group["state"] != "ready"
                                   for entry in group["houses"].values()}),
            "last_bill": last.get(vendor.id), "groups": groups, "house_ids": houses,
            "needs_rates": sum(1 for group in groups if group.get("needs_rates")),
            "checks_waiting": sum(1 for group in groups if group["state"] != "ready" and not group.get("needs_rates")),
        })
    order = {"ready": 0, "waiting": 1, "none": 2, "off": 3}
    return sorted(found, key=lambda card: (order[card["state"]], -card["houses_ready"], card["vendor"].name))
