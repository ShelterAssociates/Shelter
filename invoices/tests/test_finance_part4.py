"""An accountant's check of the invoices overview and its Excel downloads: every sheet reconciles to the bills."""

import datetime
import io
from decimal import Decimal as D

import openpyxl
from django.template import Context, Template
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from invoices import bills, copying, dashboard, downloads, money
from invoices.models import Invoice, InvoiceEvent, InvoiceHouse, InvoiceLine
from invoices.tests.seed_support import OldBills
from invoices.tests.support import DAY, make_user
from invoices.tests.test_finance_part2 import LedgerCase
from mastersheet.models import Invoice as OldInvoice
from mastersheet.models import InvoiceItems

TODAY = DAY(2026, 12, 12)
DEC = DAY(2026, 12, 1)


def ist(*parts):
    return timezone.make_aware(datetime.datetime(*parts), timezone.get_fixed_timezone(330))


def sheets(kind, city, today=TODAY, since=None):
    """{title: (header, rows)} as an accountant opens the downloaded file."""
    name, data = downloads.workbook(kind, city, today, since)
    book = openpyxl.load_workbook(io.BytesIO(data))
    found = {}
    for sheet in book.worksheets:
        rows = list(sheet.iter_rows(values_only=True))
        found[sheet.title] = (list(rows[0]), [list(row) for row in rows[1:]])
    return found


def column(header, rows, name):
    index = header.index(name)
    return [row[index] for row in rows]


def cents(values):
    """Excel floats back to paise, so sums are exact."""
    return sum((money.round2(D(str(value or 0))) for value in values), D("0"))


class LedgerBooks(LedgerCase):
    """Krupa (GST added) bill with transport, loading and a negative round-off; Navkar (no GST) bill."""

    def krupa(self, **fields):
        fields.setdefault("transport", "100")
        fields.setdefault("loading", "50.25")
        return self.enter(off=fields.pop("off", D("-0.40")), **fields)

    def navkar_bill(self, **fields):
        fields.setdefault("vendor", self.navkar)
        fields.setdefault("groups", [{"challan": "ch-2"}])
        fields.setdefault("bill_number", "NH/77")
        return self.enter(off=D("0.30"), **fields)

    def counted_bills(self):
        return list(Invoice.objects.filter(status__in=("entered", "paid"), is_practice=False))


class PurchaseRegisterTests(LedgerBooks):
    def test_purchase_register_reconciles_to_the_bills(self):
        self.krupa()
        self.navkar_bill()
        found = sheets("purchase_register", self.city)
        header, lines = found["Lines"]
        bill_header, totals = found["Bills"]
        stored = self.counted_bills()
        self.assertEqual(len(totals), 2)
        self.assertEqual(cents(column(header, lines, "Taxable")), sum(b.subtotal for b in stored))
        self.assertEqual(cents(column(header, lines, "CGST")) + cents(column(header, lines, "SGST")),
                         sum(b.gst_total for b in stored))
        for row in lines:
            self.assertEqual(row[header.index("CGST")], row[header.index("SGST")], row)
            if row[header.index("Vendor")] == "Navkar Hardware and Trading":
                self.assertEqual((row[header.index("CGST")], row[header.index("SGST")]), (0, 0), row)
        line_totals = cents(column(header, lines, "Line total"))
        charges = sum(cents(column(bill_header, totals, name)) for name in ("Transport", "Loading", "Round-off"))
        self.assertEqual(line_totals + charges, sum(b.bill_total for b in stored))
        self.assertEqual(cents(column(bill_header, totals, "Total on the bill")), sum(b.bill_total for b in stored))
        self.assertIn(D("-0.40"), [b.round_off for b in stored])

    def test_bills_sheet_names_its_columns_for_what_they_hold(self):
        """The Bills sheet puts the bill's taxable subtotal under "Material" and gives no CGST/SGST or GSTIN per bill."""
        self.krupa()
        header, rows = sheets("purchase_register", self.city)["Bills"]
        bill = self.counted_bills()[0]
        self.assertEqual(rows[0][3], float(bill.subtotal))
        self.assertNotEqual(header[3], "Material", "column 4 holds the taxable subtotal")
        for name in ("GSTIN", "CGST", "SGST"):
            self.assertIn(name, header)

    def test_cost_per_house_adds_up_to_the_bills(self):
        self.krupa()
        self.navkar_bill()
        header, rows = sheets("cost_per_house", self.city)["Houses"]
        self.assertEqual(cents(column(header, rows, "Cost")), sum(b.bill_total for b in self.counted_bills()))
        for row in rows:
            self.assertEqual(money.round2(D(str(row[header.index("Share")])) +
                                          D(str(row[header.index("Transport and round-off")]))),
                             money.round2(D(str(row[header.index("Cost")]))))

    def test_cost_per_house_names_the_sponsor_the_other_files_name(self):
        from invoices import house_report
        self.krupa()
        InvoiceHouse.objects.update(sponsor=None, sponsor_project=None, avni_sponsor_name="BAML")
        header, rows = sheets("cost_per_house", self.city)["Houses"]
        self.assertEqual(set(column(header, rows, "Sponsor")), {"BAML"})
        Invoice.objects.update(source="copied")
        InvoiceHouse.objects.update(avni_sponsor_name="")
        header, rows = sheets("cost_per_house", self.city)["Houses"]
        self.assertLessEqual(set(column(header, rows, "Sponsor")), {house_report.NO_FUNDER, house_report.NO_FUNDER_SLUM})

    def test_cancelled_practice_and_draft_bills_are_in_no_download_or_tile(self):
        from invoices.models import CitySetting
        CitySetting.objects.filter(city=self.city).update(stage=1)
        self.krupa(bill_number="PRACTICE")
        CitySetting.objects.filter(city=self.city).update(stage=2)
        bills.cancel(self.krupa(bill_number="WRONG"), self.accounts, "Entered against the wrong vendor")
        bills.save(self.form(vendor=self.navkar, groups=[{"challan": "ch-2"}], bill_number="DRAFT"), self.accounts,
                   today=TODAY)
        for kind, title in (("purchase_register", "Lines"), ("purchase_register", "Bills"), ("cost_per_house", "Houses"),
                            ("unpaid", "Unpaid")):
            self.assertEqual(sheets(kind, self.city)[title][1], [], (kind, title))
        figures = dashboard.figures(self.accounts, self.city, DEC, TODAY)
        self.assertEqual((figures["billed"]["count"], figures["paid"]["count"], figures["unpaid"]["count"]), (0, 0, 0))
        self.assertEqual((figures["by_vendor"], figures["by_sponsor"]), ([], []))
        self.assertEqual([row["billed"] for row in figures["months"]], [D("0")] * 6)

    def test_financial_year_starts_on_1_april(self):
        first = self.krupa()
        second = self.navkar_bill()
        Invoice.objects.filter(pk=first.pk).update(bill_date=DAY(2026, 3, 31))
        Invoice.objects.filter(pk=second.pk).update(bill_date=DAY(2026, 4, 1))
        header, rows = sheets("purchase_register", self.city)["Bills"]
        self.assertEqual(column(header, rows, "Bill no."), ["NH/77"])
        header, rows = sheets("cost_per_house", self.city)["Houses"]
        self.assertEqual(set(column(header, rows, "Bill no.")), {"NH/77"})
        figures = dashboard.figures(self.accounts, self.city, DEC, TODAY)
        self.assertEqual([row["vendor"] for row in figures["by_vendor"]], ["Navkar Hardware and Trading"])
        self.assertEqual(figures["unpaid"]["count"], 2, "unpaid is everything outstanding, whatever the year")
        self.assertEqual(dashboard.financial_year_start(DAY(2027, 3, 31)), DAY(2026, 4, 1))
        self.assertEqual(dashboard.financial_year_start(DAY(2027, 4, 1)), DAY(2027, 4, 1))


class PastYearTests(LedgerBooks):
    def test_last_years_purchase_register_after_1_april(self):
        """On 5 April 2027 the auditor asks for FY 2026-27; the download only ever starts at today's year."""
        import types
        from unittest import mock

        from django.urls import reverse

        class April(datetime.date):
            @classmethod
            def today(cls):
                return DAY(2027, 4, 5)

        self.krupa()
        self.client.force_login(self.accounts)
        clock = types.SimpleNamespace(date=April, datetime=datetime.datetime, timedelta=datetime.timedelta)
        with mock.patch("invoices.views.datetime", clock):
            for asked in ({"since": "2026-04-01"}, {"year": "2026"}, {"fy": "2026-27"}):
                response = self.client.get(reverse("invoices:download", args=["purchase_register"]),
                                           dict(asked, city=self.city.id))
                self.assertEqual(response.status_code, 200)
                book = openpyxl.load_workbook(io.BytesIO(response.content))
                numbers = [row[1] for row in book["Bills"].iter_rows(min_row=2, values_only=True)]
                if numbers:
                    return
        self.fail("no way to download FY 2026-27 once FY 2027-28 has begun")


class TileTests(LedgerBooks):
    def test_unpaid_tile_is_all_outstanding_whatever_the_month(self):
        bill = self.krupa()
        Invoice.objects.filter(pk=bill.pk).update(bill_date=DAY(2026, 6, 30))
        figures = dashboard.figures(self.accounts, self.city, DEC, TODAY)
        self.assertEqual((figures["billed"]["count"], figures["unpaid"]["count"]), (0, 1))
        self.assertEqual(figures["unpaid"]["oldest_days"], (TODAY - DAY(2026, 6, 30)).days)

    def test_paid_tile_and_paid_bar_agree_for_the_same_month(self):
        """A November bill paid on 5 December: the December bar says paid, the December tile says nothing paid."""
        bill = self.krupa()
        Invoice.objects.filter(pk=bill.pk).update(bill_date=DAY(2026, 11, 20))
        bill = bills.mark_paid(Invoice.objects.get(pk=bill.pk), self.accounts)
        Invoice.objects.filter(pk=bill.pk).update(paid_on=ist(2026, 12, 5, 11, 0))
        figures = dashboard.figures(self.accounts, self.city, DEC, TODAY)
        self.assertEqual(figures["months"][-1]["paid"], bill.bill_total)
        self.assertEqual(figures["paid"]["amount"], figures["months"][-1]["paid"])

    def test_paid_just_after_midnight_in_india_counts_in_that_month(self):
        """Paid at 00:30 on 1 December (IST) is 19:00 on 30 November in UTC; the bar must still say December."""
        bill = bills.mark_paid(self.krupa(), self.accounts)
        Invoice.objects.filter(pk=bill.pk).update(paid_on=ist(2026, 12, 1, 0, 30))
        months = dashboard.figures(self.accounts, self.city, DEC, TODAY)["months"]
        self.assertEqual((months[-2]["paid"], months[-1]["paid"]), (D("0"), bill.bill_total))

    def test_taken_out_of_paid_goes_back_to_unpaid_everywhere(self):
        bill = bills.mark_paid(self.krupa(), self.accounts)
        bills.take_out_of_paid(bill, self.admin, "The cheque bounced, pay again")
        figures = dashboard.figures(self.accounts, self.city, DEC, TODAY)
        self.assertEqual((figures["paid"]["count"], figures["unpaid"]["count"]), (0, 1))
        self.assertEqual(figures["months"][-1]["paid"], D("0"))
        self.assertEqual(figures["by_vendor"][0]["unpaid"], Invoice.objects.get(pk=bill.pk).bill_total)
        self.assertEqual(len(sheets("unpaid", self.city)["Unpaid"][1]), 1)
        header, rows = sheets("purchase_register", self.city)["Bills"]
        self.assertEqual(column(header, rows, "Status"), ["Entered"])

    def test_by_sponsor_per_house_rounds_half_up(self):
        """₹2,001.00 over 2 houses is ₹1,000.50 a house: half up gives ₹1,001, not banker's ₹1,000."""
        bill = self.krupa()
        houses = list(InvoiceHouse.objects.filter(line__invoice=bill).order_by("id"))
        InvoiceHouse.objects.filter(line__invoice=bill).update(share=0, charges_share=0)
        InvoiceHouse.objects.filter(pk=houses[0].pk).update(share=D("2001.00"))
        row = dashboard.figures(self.accounts, self.city, DEC, TODAY)["by_sponsor"][0]
        self.assertEqual((row["houses"], row["amount"]), (2, D("2001.00")))
        self.assertEqual(row["per_house"], D("1001"))

    def test_audit_times_are_india_times(self):
        bill = self.krupa()
        InvoiceEvent.objects.create(invoice=bill, kind="changed", user=self.accounts, at=ist(2026, 12, 10, 10, 15),
                                    before={}, after={})
        header, rows = sheets("audit", self.city)["Changes"]
        self.assertIn(datetime.datetime(2026, 12, 10, 10, 15), column(header, rows, "When"))


class CopiedBillTests(TestCase):
    def setUp(self):
        self.old = OldBills()
        self.admin = make_user("admin", superuser=True)

    def test_copied_bill_without_readable_houses_still_reaches_cost_per_house(self):
        """An old bill whose house numbers cannot be read is copied with its total but no houses: cost per house misses it."""
        InvoiceItems.objects.filter(invoice__invoice_number="N5").update(household_numbers=["x-1", "y-2"])
        for bill in OldInvoice.objects.all():
            bill.recalculate_totals()
        copying.copy_all(self.admin, apply=True, today=DAY(2026, 12, 18))
        header, rows = sheets("cost_per_house", self.old.city, since=DAY(2025, 4, 1))["Houses"]
        counted = Invoice.objects.filter(status__in=("entered", "paid"), bill_date__gte=DAY(2025, 4, 1))
        self.assertEqual(cents(column(header, rows, "Cost")), sum(b.bill_total for b in counted))

    def test_copied_paid_bill_shows_in_the_paid_bar_of_some_month(self):
        """A bill paid in the old screen has no paid date: it is in the Paid tile, never in a Paid bar."""
        OldInvoice.objects.filter(invoice_number="K3").update(paid=True)
        OldInvoice.objects.get(invoice_number="K3").recalculate_totals()
        copying.copy_all(self.admin, apply=True, today=DAY(2026, 12, 18))
        bill = Invoice.objects.get(bill_number="K3")
        self.assertEqual(bill.status, "paid")
        user = make_user("auditor", "Account")
        figures = dashboard.figures(user, self.old.city, DAY(2026, 11, 1), DAY(2026, 12, 18))
        self.assertGreater(bill.bill_total, 0)
        self.assertEqual(figures["paid"]["amount"], bill.bill_total)
        self.assertEqual(sum(row["paid"] for row in figures["months"]), bill.bill_total)


class RupeeTextTests(SimpleTestCase):
    def test_rupees(self):
        for value, text in ((D("-1234.5"), "-₹1,234.50"), (0, "₹0.00"), (D("10000000"), "₹1,00,00,000.00"),
                            (D("0.07"), "₹0.07"), (D("-0.004"), "₹0.00"), (D("123456789012.34"), "₹1,23,45,67,89,012.34"),
                            (D("99999.995"), "₹1,00,000.00"), (D("-10000000.01"), "-₹1,00,00,000.01"), (999, "₹999.00"),
                            (1000, "₹1,000.00")):
            self.assertEqual(money.rupees(value), text, value)

    def test_rates(self):
        for value, text in ((D("305.0847"), "₹305.0847"), (D("8.5"), "₹8.50"), (D("305.084"), "₹305.084"),
                            (D("0"), "₹0.00"), (D("1234.5678"), "₹1,234.5678"), (D("8.37"), "₹8.37"),
                            (D("100.1000"), "₹100.10"), (D("0.0001"), "₹0.0001")):
            self.assertEqual(money.rate_text(value), text, value)

    def test_template_filters(self):
        out = Template("{% load invoice_money %}{{ a|rupees }}|{{ b|rupees }}|{{ c|whole_rupees }}|{{ d|rate }}|{{ e|whole_rupees }}"
                       ).render(Context({"a": None, "b": D("0"), "c": D("1000.50"), "d": D("305.0847"), "e": D("-0.4")}))
        self.assertEqual(out, "—|₹0.00|₹1,001|₹305.0847|₹0")
