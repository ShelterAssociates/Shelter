"""Edge cases of the dashboard, desk, worksheet, bills, downloads, requests and rate pages."""

import datetime
import io
from decimal import Decimal as D

import openpyxl
from django.contrib.auth.models import Group
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from avni.tests.support import make_city, make_slum
from invoices import bills, dashboard, desk, downloads, money, requests
from invoices.models import AvniVendorName, ChangeRequest, CitySetting, Invoice, InvoiceEvent
from invoices.templatetags import invoice_money
from invoices.tests.bill_support import BillCase
from invoices.tests.support import DAY, make_user, make_vendor, sanitation_city

TODAY = DAY(2026, 12, 12)


def local(year, month, day, hour=0, minute=0):
    return timezone.make_aware(datetime.datetime(year, month, day, hour, minute))


class EdgeCase(BillCase):
    def setUp(self):
        super().setUp()
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.city))[0])
        self.pune = sanitation_city(make_city("Pune"))
        self.pune_slum = make_slum(self.pune, "Pune Nagar", "PN1")
        self.pune_vendor = make_vendor(self.pune, "Pune Traders")
        self.pune_user = make_user("ravi", "Account", str(self.pune))

    def enter(self, **fields):
        fields.setdefault("bill_total", str(bills.build(self.form(**fields), self.accounts, today=TODAY)["figures"].system_total))
        return bills.save(self.form(**fields), self.accounts, finish=True, today=TODAY)[0]

    def ask(self, invoice):
        return requests.ask_change(self.accounts, invoice, {"what": "quantity", "house": "hh-1", "material": self.bricks.id,
                                                           "asked_value": "200", "note": "Challan says 200"})

    def book(self, kind, city=None):
        name, data = downloads.workbook(kind, city or self.city, TODAY)
        return openpyxl.load_workbook(io.BytesIO(data))


class PermissionTests(EdgeCase):
    def test_city_of_another_city_in_the_query_falls_back_to_the_users_own(self):
        self.client.force_login(self.pune_user)
        response = self.client.get(reverse("invoices:dashboard"), {"city": self.city.id})
        self.assertEqual(response.context["city"], self.pune)
        self.assertNotContains(response, "Shree Sai Krupa")

    def test_session_city_is_dropped_once_the_user_loses_its_group(self):
        both = make_user("both", "Account", str(self.city), str(self.pune))
        self.client.force_login(both)
        self.client.get(reverse("invoices:dashboard"), {"city": self.city.id})
        both.groups.remove(Group.objects.get(name=str(self.city)))
        response = self.client.get(reverse("invoices:bills"))
        self.assertEqual(response.context["city"], self.pune)
        download = self.client.get(reverse("invoices:download", args=["unpaid"]))
        self.assertIn("pune", download["Content-Disposition"])

    def test_worksheet_and_saved_bill_of_another_city_are_refused(self):
        bill = self.enter()
        self.client.force_login(self.pune_user)
        self.assertEqual(self.client.get(reverse("invoices:worksheet", args=[self.vendor.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse("invoices:invoice", args=[bill.id])).status_code, 403)

    def test_bills_page_vendor_of_another_city_lists_nothing(self):
        self.enter()
        self.client.force_login(self.pune_user)
        response = self.client.get(reverse("invoices:bills"), {"vendor": self.vendor.id, "city": self.city.id})
        self.assertEqual(list(response.context["page"]), [])

    def test_request_of_another_city_cannot_be_withdrawn_or_seen(self):
        change = self.ask(self.enter())
        self.client.force_login(self.pune_user)
        self.assertNotContains(self.client.get(reverse("invoices:requests")), "Challan says 200")
        self.client.post(reverse("invoices:request_action", args=[change.pk, "withdraw"]), {"reason": "x"})
        self.assertEqual(ChangeRequest.objects.get(pk=change.pk).status, "open")

    def test_request_action_needs_the_csrf_token(self):
        change = self.ask(self.enter())
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.accounts)
        response = client.post(reverse("invoices:request_action", args=[change.pk, "withdraw"]), {"reason": "x"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(ChangeRequest.objects.get(pk=change.pk).status, "open")

    def test_rates_and_kits_of_another_city_are_refused(self):
        self.client.force_login(self.pune_user)
        self.assertEqual(self.client.get(reverse("invoices:rates_vendor", args=[self.vendor.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse("invoices:kits_city", args=[self.city.id])).status_code, 403)

    def test_ready_json_and_preview_of_another_citys_bill_are_refused(self):
        bill = self.enter()
        self.client.force_login(self.pune_user)
        ready = self.client.get(reverse("invoices:ready_json"), {"city": self.city.id, "vendor": self.vendor.id, "id": bill.id})
        self.assertEqual(ready.status_code, 400)
        preview = self.client.post(reverse("invoices:preview_json"), data=self.form(id=bill.id),
                                   content_type="application/json")
        self.assertEqual(preview.status_code, 403)
        self.assertNotIn("asked", preview.json())

    def test_ready_json_id_of_another_vendors_bill_is_refused(self):
        bill = self.enter()
        self.client.force_login(self.accounts)
        response = self.client.get(reverse("invoices:ready_json"), {"city": self.city.id, "vendor": self.navkar.id, "id": bill.id})
        self.assertEqual(response.status_code, 403)

    def test_downloads_of_another_city_give_the_users_own_city(self):
        self.enter()
        self.client.force_login(self.pune_user)
        response = self.client.get(reverse("invoices:download", args=["purchase_register"]), {"city": self.city.id})
        self.assertIn("pune", response["Content-Disposition"])
        book = openpyxl.load_workbook(io.BytesIO(response.content))
        self.assertEqual(book["Lines"].max_row, 1)


class QueryParamTests(EdgeCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.accounts)

    def test_bad_months_and_pages_on_the_bills_page(self):
        self.enter()
        for params in ({"month": "2026-13"}, {"month": "abc"}, {"page": "abc"}, {"page": "99999"}, {"vendor": "abc"},
                       {"vendor": "²"}, {"status": "junk"}, {"city": "²"}, {"q": "<b>"}):
            self.assertEqual(self.client.get(reverse("invoices:bills"), params, follow=True).status_code, 200, params)

    def test_dashboard_month_at_the_edge_of_the_calendar_is_not_a_crash(self):
        for month in ("0001-01", "9999-12"):
            self.assertEqual(self.client.get(reverse("invoices:dashboard"), {"month": month}).status_code, 200, month)

    def test_bills_page_month_9999_12_is_not_a_crash(self):
        self.assertEqual(self.client.get(reverse("invoices:bills"), {"month": "9999-12"}).status_code, 200)

    def test_vendor_id_beyond_a_database_integer_is_not_a_crash(self):
        self.assertEqual(self.client.get(reverse("invoices:bills"), {"vendor": "9" * 30}).status_code, 200)

    def test_unknown_download_kind_is_404(self):
        self.assertEqual(self.client.get("/invoices/downloads/nothing.xlsx").status_code, 404)


class EscapingTests(EdgeCase):
    EVIL = '</script><script>alert(1)</script>'

    def test_stored_names_are_escaped_on_every_page(self):
        self.vendor.name = "Krupa " + self.EVIL
        self.vendor.save()
        self.slum.name = "Slum " + self.EVIL
        self.slum.save()
        bill = self.enter(bill_number="B " + self.EVIL)
        self.ask(bill)
        self.client.force_login(self.accounts)
        pages = [reverse("invoices:" + name) for name in ("dashboard", "new", "bills", "to_bill", "downloads", "requests",
                                                          "vendors", "materials")]
        pages += [reverse("invoices:rates_vendor", args=[self.vendor.id]), reverse("invoices:worksheet", args=[self.vendor.id]),
                  reverse("invoices:invoice", args=[bill.id])]
        pages += [reverse("invoices:vendor", args=[self.vendor.id]) + "?tab=" + tab for tab in ("details", "names", "bills", "history")]
        for page in pages:
            response = self.client.get(page, {"city": self.city.id}) if "?" not in page else self.client.get(page)
            self.assertEqual(response.status_code, 200, page)
            self.assertNotIn(b"<script>alert(1)", response.content, page)


class MoneyFigureTests(EdgeCase):
    def test_paid_just_after_midnight_on_1_april_counts_in_april(self):
        bill = bills.mark_paid(self.enter(), self.accounts)
        Invoice.objects.filter(pk=bill.pk).update(paid_on=local(2027, 4, 1, 0, 30))
        months = dashboard.figures(self.accounts, self.city, DAY(2027, 4, 1), DAY(2027, 4, 10))["months"]
        self.assertEqual((months[-1]["label"], months[-1]["paid"]), ("Apr", bill.bill_total))

    def test_paid_tile_matches_the_paid_bar_of_the_same_month(self):
        bill = bills.mark_paid(self.enter(), self.accounts)
        Invoice.objects.filter(pk=bill.pk).update(paid_on=local(2027, 1, 5, 12))
        figures = dashboard.figures(self.accounts, self.city, DAY(2027, 1, 1), DAY(2027, 1, 10))
        self.assertEqual(figures["months"][-1]["paid"], bill.bill_total)
        self.assertEqual(figures["paid"]["amount"], figures["months"][-1]["paid"])

    def test_financial_year_starts_on_1_april(self):
        march = self.enter()
        april = self.enter(vendor=self.navkar, groups=[{"challan": "ch-2"}], bill_number="N1")
        Invoice.objects.filter(pk=march.pk).update(bill_date=DAY(2027, 3, 31))
        Invoice.objects.filter(pk=april.pk).update(bill_date=DAY(2027, 4, 1))
        figures = dashboard.figures(self.accounts, self.city, DAY(2027, 4, 1), DAY(2027, 4, 10))
        self.assertEqual([row["vendor"] for row in figures["by_vendor"]], ["Navkar Hardware and Trading"])
        self.assertEqual(sum(row["amount"] for row in figures["by_sponsor"]), Invoice.objects.get(pk=april.pk).bill_total)

    def test_by_sponsor_adds_up_with_transport_loading_and_round_off_over_two_bills(self):
        one = self.enter(transport="100", loading="33.33")
        system = bills.build(self.form(vendor=self.navkar, groups=[{"challan": "ch-2"}], bill_number="N1"), self.accounts,
                             today=TODAY)["figures"].system_total
        two = self.enter(vendor=self.navkar, groups=[{"challan": "ch-2"}], bill_number="N1", bill_total=str(system + D("0.4")),
                         reasons={"A19": "Rounded by the vendor"})
        figures = dashboard.figures(self.accounts, self.city, DAY(2026, 12, 1), TODAY)
        total = Invoice.objects.get(pk=one.pk).bill_total + Invoice.objects.get(pk=two.pk).bill_total
        self.assertEqual(sum(row["amount"] for row in figures["by_sponsor"]), total)
        self.assertEqual(figures["billed"]["amount"], total)

    def test_old_copied_bill_without_lines_counts_and_does_not_crash(self):
        old = Invoice.objects.create(vendor=self.vendor, bill_number="OLD-1", bill_date=DAY(2026, 12, 2), status="entered",
                                     bill_total=D("1000.00"), source="copied", created_by=self.admin, modified_by=self.admin)
        figures = dashboard.figures(self.accounts, self.city, DAY(2026, 12, 1), TODAY)
        self.assertEqual(figures["billed"]["amount"], D("1000.00"))
        self.assertEqual([(row["sponsor"], row["amount"]) for row in figures["by_sponsor"]],
                         [("Not split to houses (old bills)", D("1000.00"))])
        self.client.force_login(self.accounts)
        self.assertEqual(self.client.get(reverse("invoices:dashboard"), {"city": self.city.id}).status_code, 200)
        self.assertEqual(self.client.get(reverse("invoices:invoice", args=[old.id])).status_code, 200)

    def test_practice_bill_with_an_open_request_is_not_said_to_be_held(self):
        CitySetting.objects.filter(city=self.city).update(stage=1)
        practice = self.enter()
        self.assertTrue(practice.is_practice)
        self.ask(practice)
        figures = dashboard.figures(self.accounts, self.city, DAY(2026, 12, 1), TODAY)
        self.assertEqual([item for item in figures["for_you"] if item["kind"] == "held"], [])

    def test_rupees_of_negative_large_and_tiny_values(self):
        self.assertEqual(money.rupees(D("-1234567.891")), "-₹12,34,567.89")
        self.assertEqual(money.rupees(D("-0.004")), "₹0.00")
        self.assertEqual(money.rupees(D("123456789012.5"), 0), "₹1,23,45,67,89,013")
        self.assertEqual(money.rate_text(D("305.0800")), "₹305.08")
        self.assertEqual(money.rate_text(D("305.0840")), "₹305.084")
        self.assertEqual(money.rate_text(D("0.0001")), "₹0.0001")
        self.assertEqual(invoice_money.whole_rupees(None), "—")


class DownloadTests(EdgeCase):
    def test_every_download_for_a_city_with_no_bills(self):
        for kind in downloads.BUILDERS:
            book = self.book(kind, self.pune)
            self.assertTrue(book.sheetnames, kind)

    def test_dates_are_dates_and_amounts_are_numbers(self):
        self.enter()
        sheet = self.book("purchase_register")["Lines"]
        self.assertIsInstance(sheet.cell(2, 1).value, datetime.datetime)
        self.assertIsInstance(sheet.cell(2, 16).value, (int, float))
        unpaid = self.book("unpaid")["Unpaid"]
        self.assertIsInstance(unpaid.cell(2, 5).value, (int, float))

    def test_names_starting_with_equals_are_not_written_as_formulas(self):
        self.vendor.name = '=HYPERLINK("http://evil.example","Open")'
        self.vendor.save()
        bill = self.enter(bill_number="=1+1")
        requests.ask_change(self.accounts, bill, {"what": "other", "house": "hh-1", "material": self.bricks.id,
                                                  "note": "=cmd|' /C calc'!A0"})
        found = []
        for kind in downloads.BUILDERS:
            for sheet in self.book(kind).worksheets:
                found += ["{}!{}{}".format(sheet.title, cell.column_letter, cell.row)
                          for row in sheet.iter_rows() for cell in row if cell.data_type == "f"]
        self.assertEqual(found, [])

    def test_bill_with_an_apostrophe_in_its_names(self):
        self.vendor.name = "Sai's Traders"
        self.vendor.save()
        self.enter(bill_number="SK'412")
        sheet = self.book("purchase_register")["Bills"]
        self.assertEqual((sheet.cell(2, 2).value, sheet.cell(2, 3).value), ("SK'412", "Sai's Traders"))

    def test_audit_times_are_local_times(self):
        bill = self.enter()
        event = InvoiceEvent.objects.filter(invoice=bill).first()
        sheet = self.book("audit")["Changes"]
        written = sheet.cell(2, 1).value
        self.assertLess(abs((written - timezone.localtime(event.at).replace(tzinfo=None)).total_seconds()), 1, written)


class DeskAndWorksheetTests(EdgeCase):
    def test_every_desk_card_opens_its_worksheet(self):
        self.vendor.is_active = False
        self.vendor.save()
        self.client.force_login(self.accounts)
        cards = desk.cards(self.city, datetime.date.today())
        for card in cards:
            response = self.client.get(reverse("invoices:worksheet", args=[card["vendor"].id]))
            self.assertEqual(response.status_code, 200, card["vendor"].name)

    def test_saved_bill_of_an_inactive_old_vendor_loads_its_challans(self):
        old_vendor = make_vendor(self.city, "Old Vendor", is_active=False)
        old = Invoice.objects.create(vendor=old_vendor, bill_number="OLD-1", bill_date=DAY(2026, 12, 2), status="entered",
                                     bill_total=D("1000.00"), source="copied", created_by=self.admin, modified_by=self.admin)
        self.client.force_login(self.accounts)
        self.assertEqual(self.client.get(reverse("invoices:invoice", args=[old.id])).status_code, 200)
        ready = self.client.get(reverse("invoices:ready_json"), {"city": self.city.id, "vendor": old_vendor.id, "id": old.id})
        self.assertEqual(ready.status_code, 200, ready.content)

    def test_withdrawn_request_says_who_withdrew_it_and_when(self):
        change = self.ask(self.enter())
        self.client.force_login(self.accounts)
        self.client.post(reverse("invoices:request_action", args=[change.pk, "withdraw"]), {"reason": "Typed wrongly"})
        change.refresh_from_db()
        self.assertEqual(change.status, "withdrawn")
        self.assertEqual((change.answered_by, change.answered_on is not None), (self.accounts, True))


class QueryCountTests(EdgeCase):
    def count(self, url):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url, {"city": self.city.id})
        self.assertEqual(response.status_code, 200)
        return len(queries)

    def test_report_query_counts(self):
        self.client.force_login(self.accounts)
        self.enter()
        first = {name: self.count(reverse("invoices:" + name)) for name in ("dashboard", "new", "to_bill", "bills")}
        for index in range(5):
            vendor = make_vendor(self.city, "Extra {}".format(index))
            AvniVendorName.objects.create(avni_name="Extra {}".format(index), vendor=vendor, confirmed_by=self.admin,
                                          confirmed_on=timezone.now())
            uuid = "hx-{}".format(index)
            self.household(uuid, str(500 + index))
            self.tracking(uuid, p1_vendors=("Extra {}".format(index),))
            self.challan("cx-{}".format(index), str(900 + index), [uuid])
            self.paper("challan", "cx-{}".format(index))
            self.verified_house(uuid, str(500 + index), "cx-{}".format(index))
        second = {name: self.count(reverse("invoices:" + name)) for name in ("dashboard", "new", "to_bill", "bills")}
        for index in range(3):
            slum = make_slum(self.city, "Extra slum {}".format(index), "XS{}".format(index))
            uuid = "hs-{}".format(index)
            self.household(uuid, "700", slum=slum)
            self.challan("cs-{}".format(index), str(950 + index), [uuid], slum=slum)
        third = {name: self.count(reverse("invoices:" + name)) for name in ("dashboard", "new", "to_bill", "bills")}
        downloads_count = {}
        for kind in downloads.BUILDERS:
            with CaptureQueriesContext(connection) as queries:
                downloads.workbook(kind, self.city, TODAY)
            downloads_count[kind] = len(queries)
        print("\nQUERIES base", first, "+5 named vendors", second, "+3 challan slums", third, "downloads", downloads_count)
        self.assertLessEqual(second["dashboard"] - first["dashboard"], 5 * 2)
        self.assertLessEqual(third["to_bill"] - second["to_bill"], third["new"] - second["new"],
                             "to_bill reads the slums no more often than the desk")
