"""Hints for the person entering a bill: why the paper's total may differ, and the usual transport."""

from decimal import Decimal

from invoices import money

GST_SLABS = tuple(Decimal(rate) for rate in ("0", "5", "12", "18", "28"))
CLOSE = Decimal("1")
MAX_HINTS = 3


def median(amounts):
    amounts = sorted(amounts)
    if not amounts:
        return None
    middle = len(amounts) // 2
    return amounts[middle] if len(amounts) % 2 else money.round2((amounts[middle - 1] + amounts[middle]) / 2)


def difference_hints(draft):
    """Likely causes when the total on the bill and the system's total differ by more than a rupee."""
    figures = draft["figures"]
    if figures.bill_total is None or abs(figures.round_off) <= CLOSE:
        return []
    difference = figures.round_off
    more = "more" if difference > 0 else "less"
    hints = []
    added = draft["vendor"].gst_mode == "added"
    for line in draft["lines"]:
        for house in line["houses"]:
            if house["quantity"] is None:
                continue
            cost = money.line([house["quantity"]], line["rate"], line["gst_percent"], added).line_total
            if abs(abs(difference) - cost) <= CLOSE:
                hints.append("The bill is {} {}: about house {}'s {} ({}). Is a house {} here?".format(
                    money.rupees(abs(difference)), more, house["number"], line["material"].name, money.rupees(cost),
                    "missing" if difference > 0 else "extra"))
                break
    for line in draft["lines"]:
        quantities = [house["quantity"] for house in line["houses"] if house["quantity"] is not None]
        for slab in GST_SLABS:
            if slab == line["gst_percent"] or not added:
                continue
            change = money.line(quantities, line["rate"], slab, True).line_total - line["figures"].line_total
            if abs(difference - change) <= CLOSE:
                hints.append("{} at {}% GST instead of {}% gives the bill's total".format(
                    line["material"].name, slab.normalize(), line["gst_percent"].normalize()))
    if difference > 0 and not draft["transport"] and not draft["loading"]:
        hints.append("The bill is {} more: is transport or loading on the vendor's bill and not typed?".format(
            money.rupees(difference)))
    return hints[:MAX_HINTS]


def transport_hint(vendor, city, invoice=None):
    """"Usually ₹500 (last 6 bills)" from the vendor's last six bills with transport, or ""."""
    from invoices.models import Invoice

    bills = Invoice.objects.filter(vendor=vendor, transport__gt=0, is_practice=False).exclude(status="cancelled")
    if invoice is not None and invoice.pk:
        bills = bills.exclude(pk=invoice.pk)
    amounts = list(bills.order_by("-bill_date", "-id").values_list("transport", flat=True)[:6])
    usual = median(amounts)
    return "Usually {} (last {} bills)".format(money.rupees(usual), len(amounts)) if usual is not None else ""
