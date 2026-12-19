"""Bill arithmetic on Decimal: rounded half up to the paisa, only at the points named in each function."""

import re
from collections import namedtuple
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Context, Decimal, localcontext

CENT = Decimal("0.01")
ZERO = Decimal("0.00")

Line = namedtuple("Line", "quantity taxable cgst sgst gst line_total")
Bill = namedtuple("Bill", "subtotal gst_total transport loading system_total bill_total round_off")

HOUSE = re.compile(r"^0*(\d+)\s*([A-Za-z]*)$")
CONTEXT = Context(prec=40, rounding=ROUND_HALF_UP)


def to_decimal(value):
    """A stored or typed number as Decimal; floats go through str() so 8.5 stays 8.5. NaN and infinity are refused."""
    if value is None or value == "":
        return Decimal("0")
    number = Decimal(str(value)) if isinstance(value, float) else Decimal(value)
    if not number.is_finite():
        raise ValueError("not a number: {}".format(value))
    return number


def round2(value):
    with localcontext(CONTEXT):
        return to_decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def line(quantities, rate, gst_percent, gst_added):
    """Taxable is rounded once; CGST and SGST are each rounded, so they are always equal."""
    with localcontext(CONTEXT):
        quantity = sum((to_decimal(q) for q in quantities), Decimal("0"))
        taxable = round2(quantity * to_decimal(rate))
        half = round2(taxable * to_decimal(gst_percent) / 200) if gst_added else ZERO
        return Line(quantity, taxable, half, half, half + half, taxable + half + half)


def bill(lines, transport, loading, bill_total):
    with localcontext(CONTEXT):
        return bill_figures(lines, transport, loading, bill_total)


def bill_figures(lines, transport, loading, bill_total):
    subtotal = sum((item.taxable for item in lines), ZERO)
    gst_total = sum((item.gst for item in lines), ZERO)
    transport, loading = round2(transport), round2(loading)
    system_total = subtotal + gst_total + transport + loading
    if bill_total is None:
        return Bill(subtotal, gst_total, transport, loading, system_total, None, None)
    bill_total = round2(bill_total)
    return Bill(subtotal, gst_total, transport, loading, system_total, bill_total, bill_total - system_total)


def house_order(number):
    """Natural order of house numbers: 3, 3A, 5, 12; anything else after them."""
    found = HOUSE.match(str(number).strip())
    if not found:
        return (10 ** 9, str(number))
    return (int(found.group(1)), found.group(2).upper())


def split(amount, weights):
    """{house: share} adding up to amount exactly: floors to the paisa, leftover paise to the largest remainders.

    The amount must be in whole paise and the weights 0 or more; when every weight is 0, only a zero amount can be split.
    """
    with localcontext(CONTEXT):
        amount = to_decimal(amount)
        if amount != amount.quantize(CENT):
            raise ValueError("an amount in whole paise is needed: {}".format(amount))
        amount = amount.quantize(CENT)
        values = {key: to_decimal(w) for key, w in weights.items()}
        if any(value < 0 for value in values.values()):
            raise ValueError("a weight below 0")
        total = sum(values.values(), Decimal("0"))
        if total == 0:
            if amount == 0:
                return {key: ZERO for key in weights}
            raise ValueError("all weights are zero")
        exact = {key: amount * value / total for key, value in values.items()}
        shares = {key: (value / CENT).to_integral_value(rounding=ROUND_FLOOR) * CENT for key, value in exact.items()}
        left = int(((amount - sum(shares.values(), ZERO)) / CENT).to_integral_value())
        order = sorted(weights, key=lambda key: (-(exact[key] - shares[key]), house_order(key)))
        for key in order[:left]:
            shares[key] += CENT
        return {key: share.quantize(CENT) for key, share in shares.items()}


def charges(figures):
    """What is shared equally over the bill's houses: transport, loading and the round-off, so houses add up to the bill."""
    return figures.transport + figures.loading + (figures.round_off or ZERO)


def broken_rules(figures, lines, line_shares, charges_shares):
    """Names of the money rules the bill breaks; an empty list means it adds up."""
    broken = []
    if figures.subtotal != sum((item.taxable for item in lines), ZERO):
        broken.append("subtotal")
    if figures.gst_total != sum((item.gst for item in lines), ZERO):
        broken.append("gst_total")
    if any(item.cgst != item.sgst or item.gst != item.cgst + item.sgst for item in lines):
        broken.append("cgst_sgst")
    if len(line_shares) != len(lines) or any(
            sum(shares.values(), ZERO) != item.line_total for shares, item in zip(line_shares, lines)):
        broken.append("line_shares")
    if sum(charges_shares.values(), ZERO) != charges(figures):
        broken.append("charges_shares")
    if figures.bill_total is not None:
        parts = figures.subtotal + figures.gst_total + figures.transport + figures.loading
        if figures.system_total != parts or parts + figures.round_off != figures.bill_total:
            broken.append("bill_total")
    return broken


def rupees(amount, places=2):
    """₹1,23,456.70: Indian grouping, two decimals (or the places given)."""
    value = to_decimal(amount).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP, context=CONTEXT)
    sign = "-" if value < 0 else ""
    whole, _, paise = "{:.{}f}".format(abs(value), places).partition(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return "{}₹{}{}".format(sign, ",".join(groups + [tail]), "." + paise if paise else "")


def rate_text(rate):
    """A rate in rupees: two decimals, or up to four when the rate has them (₹8.50, ₹305.0847)."""
    text = rupees(rate, 4)
    return text[:-2] if text.endswith("00") else text.rstrip("0")


def plain(value):
    """A Decimal as typed: 230, not 230.000 or 2.3E+2."""
    return "{:f}".format(value.normalize()) if value is not None else ""
