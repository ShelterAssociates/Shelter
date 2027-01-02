"""Figures for the invoices dashboard. Only entered and paid bills count: never drafts, practice or cancelled bills."""

import datetime
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from dateutil.relativedelta import relativedelta
from django.db.models import Q
from django.utils import timezone

from invoices.models import ChangeRequest, Invoice, InvoiceHouse, InvoiceLine, Vendor
from mastersheet.sheet import not_given
from mastersheet.sheet.select import house_test
from utils import day_range

ZERO = Decimal("0.00")
COUNTED = ("entered", "paid")
NOT_SPLIT = "Not split to houses (old bills)"


def in_city(rows, city, prefix=""):
    lines = prefix + "lines__slum__electoral_ward__administrative_ward__city"
    return rows.filter(Q(**{lines: city}) | Q(**{prefix + "lines": None, prefix + "vendor__city": city})).distinct()


def of_city(city):
    """The same bills as in_city without its joins, so a list stays fast: a line in the city, or no line and its vendor there."""
    lines = InvoiceLine.objects.order_by()
    return Invoice.objects.filter(
        Q(pk__in=lines.filter(slum__electoral_ward__administrative_ward__city=city).values("invoice").distinct())
        | Q(vendor__city=city) & ~Q(pk__in=lines.values("invoice").distinct()))


def billed_vendors(city):
    """The vendors with a line on a bill of the city, also those kept under another city."""
    lines = InvoiceLine.objects.filter(slum__electoral_ward__administrative_ward__city=city).order_by()
    return Vendor.objects.filter(pk__in=lines.values("invoice__vendor"))


def counted(city):
    return of_city(city).filter(status__in=COUNTED, is_practice=False).select_related("vendor")


def total(bills):
    return sum((bill.bill_total or ZERO for bill in bills), ZERO)


def paid_day(bill):
    """The day a bill was paid: its payment date, else the day it was marked paid (India), else its bill date (a bill
    copied as paid from the old screen has neither)."""
    if bill.payment_date:
        return bill.payment_date
    return timezone.localtime(bill.paid_on).date() if bill.paid_on else bill.bill_date


def unsplit(bill, houses_total):
    """What of a bill no house carries (an old bill whose house numbers could not be read)."""
    return (bill.bill_total or ZERO) - houses_total


def financial_year_start(day):
    return datetime.date(day.year if day.month >= 4 else day.year - 1, 4, 1)


EVERY_YEAR = datetime.date.min


def not_given_since(today):
    """Houses completed without some material are shown from 1 April of the last financial year unless asked otherwise."""
    return financial_year_start(today) - relativedelta(years=1)


def completed_not_given(city, today, asked=None):
    """(rows, first day, last day or None) of the city's completed houses with material not given (mastersheet.sheet.not_given).

    asked: cycle, from and to of utils.day_range ("" from last year on, "all" for every date; old links: fy), phase, bill ("yes" / "no") and house (whole numbers: "42, 86")."""
    asked = asked or {}
    chosen = day_range.read(asked)
    since, until = chosen["since"], chosen["until"]
    if until or "all" in (asked.get("cycle"), asked.get("fy")):
        since = since or EVERY_YEAR
    since = since or not_given_since(today)
    rows = not_given.for_city(city, since)
    if until is not None:
        rows = [row for row in rows if row["completed"] <= until]
    if asked.get("phase") in not_given.PHASE_DATES:
        rows = [row for row in rows if asked["phase"] in row["phases"]]
    if asked.get("bill") in ("yes", "no"):
        rows = [row for row in rows if bool(row["bills"]) == (asked["bill"] == "yes")]
    wanted = house_test((asked.get("house") or "")[:200])
    if wanted:
        rows = [row for row in rows if wanted(row["house"])]
    return rows, since, until


def figures(user, city, month, today):
    from invoices import shifted_bills
    from invoices.house_report import Funders

    bills = list(counted(city))
    month_end = month + relativedelta(months=1)
    in_month = [bill for bill in bills if month <= bill.bill_date < month_end]
    paid_in_month = [bill for bill in bills if bill.status == "paid" and month <= paid_day(bill) < month_end]
    unpaid = [bill for bill in bills if bill.status == "entered"]
    fy = financial_year_start(today)
    months = []
    for back in range(5, -1, -1):
        first = month - relativedelta(months=back)
        last = first + relativedelta(months=1)
        months.append({
            "label": first.strftime("%b"),
            "billed": total(bill for bill in bills if first <= bill.bill_date < last),
            "paid": total(bill for bill in bills if bill.status == "paid" and first <= paid_day(bill) < last),
        })
    by_vendor = defaultdict(lambda: {"billed": ZERO, "paid": ZERO, "unpaid": ZERO, "oldest": None})
    for bill in bills:
        if bill.bill_date < fy:
            continue
        row = by_vendor[bill.vendor_id]
        row["vendor"] = bill.vendor.name
        row["billed"] += bill.bill_total or ZERO
        if bill.status == "paid":
            row["paid"] += bill.bill_total or ZERO
        else:
            row["unpaid"] += bill.bill_total or ZERO
            row["oldest"] = min(row["oldest"] or bill.bill_date, bill.bill_date)
    sponsors = defaultdict(lambda: {"houses": set(), "amount": ZERO})
    year_bills = {bill.pk: bill for bill in bills if bill.bill_date >= fy}
    carried = defaultdict(lambda: ZERO)
    houses = list(InvoiceHouse.objects.filter(line__invoice__in=list(year_bills), is_active=True).select_related(
        "sponsor", "sponsor_project", "line"))
    funders = Funders({house.slum_id for house in houses})
    for house in houses:
        row = sponsors[funders.donor(
            year_bills[house.line.invoice_id].source, house.slum_id, house.household_number,
            house.sponsor_project.name if house.sponsor_project else "", house.sponsor.organization_name if house.sponsor else "",
            house.avni_sponsor_name)]
        row["houses"].add((house.slum_id, house.household_key))
        row["amount"] += house.share + house.charges_share
        carried[house.line.invoice_id] += house.share + house.charges_share
    for pk, bill in year_bills.items():
        left = unsplit(bill, carried[pk])
        if left:
            sponsors[NOT_SPLIT]["amount"] += left
    drafts = in_city(Invoice.objects.filter(status="draft", is_practice=False), city).select_related("vendor").order_by(
        "-modified_on")[:5]
    held = in_city(Invoice.objects.filter(status="entered", is_practice=False,
                                          change_requests__status__in=("open", "corrected")), city)
    answered = ChangeRequest.objects.filter(
        asked_by=user, status__in=("done", "rejected"), answered_on__gte=timezone.now() - datetime.timedelta(days=7),
        slum__electoral_ward__administrative_ward__city=city).order_by("-answered_on")[:5]
    for_you = [{"kind": "draft", "text": "Draft {} · {}".format(bill.bill_number, bill.vendor.name), "invoice": bill.pk}
               for bill in drafts]
    if held.exists():
        for_you.append({"kind": "held", "text": "{} bill{} cannot be paid yet: requests still open".format(
            held.count(), "s" if held.count() != 1 else ""), "invoice": None})
    waits = shifted_bills.waiting_in(city)
    if waits:
        for_you.append({"kind": "shifted", "text": "{} for a house change: material was shifted".format(
            "1 bill waits" if waits == 1 else "{} bills wait".format(waits)), "invoice": None})
    for_you += [{"kind": "answer", "text": "Data team {}: house {} ({})".format(
        "corrected" if request.status == "done" else "rejected", request.household_number, request.get_what_display().lower()),
        "invoice": request.invoice_id} for request in answered]
    return {
        "billed": {"amount": total(in_month), "count": len(in_month)},
        "paid": {"amount": total(paid_in_month), "count": len(paid_in_month)},
        "unpaid": {"amount": total(unpaid), "count": len(unpaid),
                   "oldest_days": (today - min(bill.bill_date for bill in unpaid)).days if unpaid else None},
        "months": months,
        "most": max([row["billed"] for row in months] + [row["paid"] for row in months] + [Decimal("1")]),
        "by_vendor": sorted([dict(row, oldest_days=(today - row["oldest"]).days if row["oldest"] else None)
                             for row in by_vendor.values()], key=lambda row: -row["billed"]),
        "by_sponsor": sorted([{"sponsor": name, "houses": len(row["houses"]), "amount": row["amount"],
                               "per_house": (row["amount"] / len(row["houses"])).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                               if row["houses"] else ZERO} for name, row in sponsors.items()],
                             key=lambda row: (row["sponsor"] == NOT_SPLIT, -row["amount"])),
        "for_you": for_you,
    }
