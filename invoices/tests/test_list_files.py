"""The Download Excel button of All bills, Vendors, Materials and kits, and a vendor's Rates and Bills."""

import datetime
import io
from decimal import Decimal as D

import openpyxl
from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from invoices import bills
from invoices.models import Vendor
from invoices.tests.support import add_rate, make_user
from invoices.tests.test_dashboard import TODAY
from invoices.tests.test_marks import PAID, MarksCase


class ListFilesCase(MarksCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.accounts)

    def book(self, name, args=(), **query):
        answer = self.client.get(reverse("invoices:" + name, args=args), dict(query, format="xlsx"))
        self.assertEqual((answer.status_code, answer["Cache-Control"]), (200, "private, no-store"))
        self.assertIn("attachment", answer["Content-Disposition"])
        return openpyxl.load_workbook(io.BytesIO(answer.content))

    def rows(self, book, title):
        lines = [list(row) for row in book[title].iter_rows(values_only=True)]
        return [dict(zip(lines[0], line)) for line in lines[1:]]

    def bills(self, **query):
        return self.rows(self.book("bills", city=self.city.id, **query), "Bills")


class BillsFileTests(ListFilesCase):
    def test_a_row_says_what_the_page_says(self):
        bills.set_payment_date(self.bill, self.accounts, PAID, today=TODAY)
        bills.set_collected(self.bill, self.accounts, True)
        bills.add_note(self.bill, self.accounts, "=1+1")
        bill, row = self.fresh(), self.bills(status="paid")[0]
        self.assertEqual((row["Bill no."], row["Vendor"], row["Status"], row["Payment"], row["Paper bill collected"], row["From"], row["Trial"]),
                         (bill.bill_number, bill.vendor.name, "Paid", "Paid", "Yes", "New form", None))
        self.assertEqual((row["Payment date"].date(), row["Bill date"].date()), (PAID, bill.bill_date))
        self.assertEqual((D(str(row["Vendor bill total"])), D(str(row["System total"]))), (bill.bill_total, bill.system_total))
        self.assertIn("=1+1", row["Notes"])
        self.assertTrue(row["Collected on"] and row["Collected by"] and row["Added by"])

    def test_not_paid_trial_draft_and_difference(self):
        self.copied("TR/1", status="entered", source="page", is_practice=True, bill_total=D("90"))
        self.copied("DR/1", status="draft", source="page", bill_total=None)
        found = {row["Bill no."]: row for row in self.bills(status="")}
        trial, draft = found["TR/1"], found["DR/1"]
        self.assertEqual((trial["Payment"], trial["Paper bill collected"], trial["Trial"], trial["Difference"]), ("Not paid", "No", "Trial", -10))
        self.assertEqual((draft["Payment"], draft["Paper bill collected"], draft["Difference"]), (None, None, None))

    def test_every_page_of_the_filtered_list_and_the_filters(self):
        for number in range(60):
            self.copied("M/{}".format(number), status="paid" if number % 2 else "entered")
        self.assertEqual(len(self.bills(source="copied", page=2)), 60)
        self.assertEqual(len(self.bills(source="copied", status="paid")), 30)
        book = self.book("bills", city=self.city.id, source="copied", status="paid", q="M/", vendor=self.vendor.id)
        used = {row["Filter"]: row["Value"] for row in self.rows(book, "Filters used")}
        self.assertEqual((used["Status"], used["From"], used["Search"], used["Vendor"], used["Rows"]), ("Paid", "Old screen", "M/", self.vendor.name, 30))

    def test_the_file_does_not_change_the_remembered_filters(self):
        self.client.get(reverse("invoices:bills"), {"city": self.city.id, "status": "paid"})
        self.bills(status="entered")
        self.assertIn("status=paid", self.client.get(reverse("invoices:bills"), {"city": self.city.id})["Location"])

    def test_text_like_a_formula_is_text(self):
        self.copied("=HYPERLINK(1)")
        sheet = self.book("bills", city=self.city.id, source="copied")["Bills"]
        self.assertEqual((sheet["A2"].data_type, sheet["A2"].value), ("s", "=HYPERLINK(1)"))

    def test_no_query_per_row(self):
        def queries():
            with CaptureQueriesContext(connection) as found:
                self.bills(status="")
            return len(found)

        bills.add_note(self.bill, self.accounts, "One")
        few = queries()
        for number in range(20):
            bill = self.copied("M/{}".format(number), collected_on=self.bill.created_on, collected_by=self.accounts)
            bills.add_note(bill, self.accounts, "Note")
        self.assertEqual(queries(), few)

    def test_the_button_carries_the_filters(self):
        page = self.client.get(reverse("invoices:bills"), {"city": self.city.id, "status": "paid", "paper": "no"})
        self.assertContains(page, "?city={}&amp;status=paid&amp;paper=no&amp;format=xlsx".format(self.city.id))


class OtherFilesTests(ListFilesCase):
    def test_vendors(self):
        Vendor.objects.filter(pk=self.navkar.pk).update(is_active=False, phone="+91 20")
        rows = {row["Vendor"]: row for row in self.rows(self.book("vendors", city=self.city.id), "Vendors")}
        self.assertEqual(set(rows), set(Vendor.objects.filter(city=self.city).values_list("name", flat=True)))
        self.assertEqual((rows[self.navkar.name]["State"], rows[self.navkar.name]["Phone"]), ("Switched off", "+91 20"))

    def test_materials_and_kits(self):
        book = self.book("materials")
        self.assertEqual(book.sheetnames, ["Materials", "Kits", "Filters used"])
        self.assertIn(self.bill.lines.first().material.name, [row["Material"] for row in self.rows(book, "Materials")])
        self.assertEqual(self.book("kits_city", [self.city.pk]).sheetnames, ["Kits", "Filters used"])

    def test_rates_earlier_ones_too(self):
        material, today = self.bill.lines.first().material, datetime.date.today()
        before = len(self.rows(self.book("vendor", [self.vendor.pk], tab="rates"), "Rates"))
        add_rate(self.vendor, material, "99", "18", today, self.accounts)
        rows = self.rows(self.book("vendor", [self.vendor.pk], tab="rates"), "Rates")
        self.assertEqual(len(rows), before + 1)
        states = [row["This rate"] for row in rows if row["Material"] == material.name]
        self.assertEqual((states[0], set(states[1:])), ("In use", {"Earlier rate"}))

    def test_bills_of_a_vendor_all_of_them(self):
        for number in range(105):
            self.copied("M/{}".format(number))
        self.assertEqual(len(self.rows(self.book("vendor", [self.vendor.pk], tab="bills"), "Bills")), 106)

    def test_the_buttons(self):
        for name, args, query in (("vendors", (), {"city": self.city.id}), ("materials", (), {}), ("kits_city", (self.city.pk,), {}),
                                  ("vendor", (self.vendor.pk,), {"tab": "rates"}), ("vendor", (self.vendor.pk,), {"tab": "bills"})):
            self.assertContains(self.client.get(reverse("invoices:" + name, args=args), query), "Download Excel")


class WhoMayTests(ListFilesCase):
    def test_only_accounts_of_the_city(self):
        addresses = [(reverse("invoices:" + name, args=args), dict(query, format="xlsx")) for name, args, query in (
            ("bills", (), {"city": self.city.id}), ("vendors", (), {"city": self.city.id}), ("materials", (), {}),
            ("kits_city", (self.city.pk,), {}), ("vendor", (self.vendor.pk,), {"tab": "rates"}), ("vendor", (self.vendor.pk,), {"tab": "bills"}))]
        other = make_user("other", "Account")
        other.groups.add(Group.objects.get_or_create(name="Pune")[0])
        for user in (None, make_user("plain")):
            self.client.logout()
            if user:
                self.client.force_login(user)
            for address, query in addresses:
                answer = self.client.get(address, query)
                self.assertNotEqual((answer.status_code, answer.get("Content-Type", "")[:15]), (200, "application/vnd"), address)
        self.client.force_login(other)
        for address, query in addresses:
            answer = self.client.get(address, query)
            if address.startswith("/invoices/vendors/") and query.get("tab") or "/kits/" in address:
                self.assertNotIn("spreadsheetml", answer.get("Content-Type", ""))
            if "spreadsheetml" not in answer.get("Content-Type", ""):
                continue
            book = openpyxl.load_workbook(io.BytesIO(answer.content))
            for sheet in book:
                text = " ".join(str(value) for row in sheet.iter_rows(values_only=True) for value in row if value)
                self.assertNotIn(self.bill.bill_number, text)
                if sheet.title != "Materials":        # the page names every city's vendors of a material too
                    self.assertNotIn(self.vendor.name, text)

    def test_names_of_another_city_stay_there(self):
        other = make_user("elsewhere_accounts", "Account", "ulb:Pune")
        vendor = Vendor.objects.filter(city=self.city).exclude(rates=None).first() or self.vendor
        self.assertIn(vendor.name, str(self.rows(self.book("materials", city=self.city.id), "Materials")))
        self.client.force_login(other)
        self.assertNotIn(vendor.name, str(self.rows(self.book("materials"), "Materials")))
        self.assertNotIn(vendor.name, self.client.get(reverse("invoices:materials")).content.decode())

    def test_reasons_and_notes_are_cleaned(self):
        bills.set_payment_date(self.bill, self.accounts, PAID, today=TODAY)
        boss = make_user("boss_clean", superuser=True)
        bills.take_out_of_paid(self.fresh(), boss, "Paid\x00 by mistake\ud800, take it out")
        self.assertEqual(self.fresh().events.latest("id").comment, "Paid by mistake, take it out")
        bills.cancel(self.fresh(), boss, "Entered\x00 twice by mistake")
        self.assertEqual(self.fresh().cancel_reason, "Entered twice by mistake")
