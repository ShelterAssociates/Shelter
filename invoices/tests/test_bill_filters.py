"""All bills never drops a filter silently; vendors with bills in other cities; a copied bill whose old bill was deleted."""

import json
from decimal import Decimal as D

from django.contrib.auth.models import Group
from django.urls import reverse
from django.utils import timezone

from avni.tests.support import make_city, make_slum
from invoices import bills, copying, house_report
from invoices.models import Invoice, InvoiceEvent, InvoiceHouse, InvoiceLine
from invoices.tests.support import make_user, make_vendor, sanitation_city
from invoices.tests.test_copying import CopyCase
from invoices.tests.test_list_files import ListFilesCase
from mastersheet.models import Invoice as OldInvoice
from mastersheet.models import InvoiceItems
from sponsor.models import SponsorProject


class TwoCitiesCase(ListFilesCase):
    """self.vendor is of Thane; OTHER/1 is its bill for a slum of Pune."""

    def setUp(self):
        super().setUp()
        self.pune = sanitation_city(make_city("Pune"))
        self.accounts.groups.add(Group.objects.get_or_create(name="Pune")[0])
        self.pune_vendor = make_vendor(self.pune, "Pune Traders")
        self.away = self.copied("OTHER/1")
        self.local = self.copied("PUNE/1", vendor=self.pune_vendor)
        slum = make_slum(self.pune, "Patil Estate", "PE1")
        for bill in (self.away, self.local):
            InvoiceLine.objects.create(invoice=bill, material=self.bricks, slum=slum, phase="p1", source="copied", rate=D("1"), gst_percent=D("0"))

    def page(self, city=None, **query):
        return self.client.get(reverse("invoices:bills"), dict({"city": (city or self.pune).id}, **query))

    def numbers(self, city=None, **query):
        return sorted(bill.bill_number for bill in self.page(city, **query).context["page"])


class VendorFilterTests(TwoCitiesCase):
    def test_a_vendor_of_another_city_is_offered_and_filters(self):
        page = self.page(vendor=self.vendor.id)
        self.assertEqual([bill.bill_number for bill in page.context["page"]], ["OTHER/1"])
        self.assertContains(page, '<option value="{}" selected>{} ({})</option>'.format(self.vendor.id, self.vendor.name, self.city))
        self.assertContains(page, '<option value="{}">Pune Traders</option>'.format(self.pune_vendor.id))
        self.assertEqual(self.numbers(status=""), ["OTHER/1", "PUNE/1"])
        self.assertEqual(self.numbers(self.city, vendor=self.vendor.id), ["SK/412"])

    def test_a_vendor_with_old_bills_only_offers_them(self):
        page = self.page(vendor=self.vendor.id, source="new")
        self.assertEqual(list(page.context["page"]), [])
        self.assertContains(page, "With From set to All there is 1:")
        self.assertContains(page, '<a href="?city={}&amp;vendor={}">show it</a>'.format(self.pune.id, self.vendor.id))
        self.assertNotContains(self.page(vendor=self.vendor.id), "With From set to All")

    def test_the_excel_has_the_same_bills_and_names_the_vendor(self):
        book = self.book("bills", city=self.pune.id, vendor=self.vendor.id)
        self.assertEqual([row["Bill no."] for row in self.rows(book, "Bills")], ["OTHER/1"])
        self.assertIn(["Vendor", self.vendor.name], [list(row) for row in book["Filters used"].iter_rows(values_only=True)])

    def test_the_downloads_page_offers_the_same_billed_vendors(self):
        self.assertEqual({pk for pk, name in house_report.choices(self.pune)["vendors"]}, {self.vendor.id, self.pune_vendor.id})

    def test_what_is_not_known_shows_no_bill_and_says_so(self):
        for query, name in (({"vendor": self.navkar.id}, "Vendor"), ({"vendor": "999999"}, "Vendor"), ({"vendor": "x"}, "Vendor"),
                            ({"status": "x"}, "Status"), ({"source": "x"}, "From"), ({"paper": "x"}, "Paper bill"), ({"payment": "x"}, "Payment"),
                            ({"cycle": "x"}, "Bill date"), ({"fy": "20"}, "Bill date"), ({"month": "2026-13"}, "Bill date"),
                            ({"cycle": "custom", "from": "x"}, "Bill date")):
            page = self.page(**query)
            self.assertEqual(list(page.context["page"]), [], query)
            self.assertContains(page, "No bill is shown: {} ".format(name))
            self.assertNotContains(page, "Download Excel")
            book = self.book("bills", city=self.pune.id, **query)
            self.assertEqual(self.rows(book, "Bills"), [], query)
            self.assertIn([name, "Not known, so no bill is shown"], [list(row) for row in book["Filters used"].iter_rows(values_only=True)])

    def test_an_unknown_filter_is_not_remembered(self):
        self.page(paper="no")
        self.page(vendor="999999")
        self.assertEqual(self.page()["Location"], "/invoices/bills/?paper=no&city={}".format(self.pune.id))

    def test_an_empty_custom_range_is_every_date(self):
        self.assertEqual(self.numbers(cycle="custom"), ["OTHER/1", "PUNE/1"])

    def test_old_links_to_the_trial_bills_choose_trial_in_from(self):
        self.copied("TR/1", source="page", status="entered", is_practice=True)
        page = self.page(self.city, status="practice")
        self.assertEqual([bill.bill_number for bill in page.context["page"]], ["TR/1"])
        self.assertContains(page, '<option value="trial" selected>')

    def test_a_remembered_vendor_goes_with_a_word_and_stays_where_it_has_bills(self):
        self.page(self.city, vendor=self.navkar.id)
        answer = self.client.get(reverse("invoices:bills"), {"city": self.pune.id}, follow=True)
        self.assertContains(answer, "the vendor chosen before has no bill in Pune")
        self.page(self.city, vendor=self.vendor.id)
        self.assertIn("vendor={}".format(self.vendor.id), self.page()["Location"])


class VendorLinkTests(TwoCitiesCase):
    def tab(self):
        return self.client.get(reverse("invoices:vendor", args=[self.vendor.id]), {"tab": "bills"})

    def test_the_other_cities_with_their_count(self):
        link = '<a href="/invoices/bills/?city={}&amp;vendor={}">Pune (1 bill)</a>'.format(self.pune.id, self.vendor.id)
        self.assertContains(self.tab(), link)
        self.assertEqual(self.numbers(vendor=self.vendor.id), ["OTHER/1"])

    def test_a_city_the_user_does_not_cover_shows_nowhere(self):
        self.accounts.groups.remove(Group.objects.get(name="Pune"))
        page = self.tab()
        self.assertNotContains(page, "OTHER/1")
        self.assertNotContains(page, "Pune")
        self.assertContains(page, "SK/412")
        self.assertEqual([row["Bill no."] for row in self.rows(self.book("vendor", [self.vendor.id], tab="bills"), "Bills")], ["SK/412"])

    def test_the_vendor_card_opens_the_bills_of_the_chosen_city(self):
        page = self.client.get(reverse("invoices:new"), {"city": self.city.id})
        self.assertContains(page, "/invoices/bills/?city={}&amp;vendor={}&amp;source=new".format(self.city.id, self.vendor.id))
        self.assertEqual(self.numbers(self.city, vendor=self.vendor.id, source="new"), ["SK/412"])


class ListTests(TwoCitiesCase):
    def test_collected_is_for_entered_and_paid_bills(self):
        for bill in (self.bill, self.copied("PAID/1"), self.copied("GONE/1", source="page", status="entered")):
            bills.set_collected(bill, self.accounts, True)
        bills.cancel(Invoice.objects.get(bill_number="GONE/1"), self.accounts, "Entered against the wrong vendor")
        self.assertEqual(self.numbers(self.city, paper="yes"), ["PAID/1", "SK/412"])
        row = next(row for row in self.bills(status="cancelled") if row["Bill no."] == "GONE/1")
        self.assertEqual((row["Paper bill collected"], row["Collected on"], row["Collected by"]), (None, None, None))

    def test_the_count_names_the_trial_bills(self):
        self.assertContains(self.page(self.city, status="entered"), "1 bill.")
        self.copied("TR/1", source="page", status="entered", is_practice=True)
        self.assertContains(self.page(self.city, status="entered"), "2 bills, 1 of them trial")

    def test_challans_and_sponsor_projects_in_the_file(self):
        project = SponsorProject.objects.exclude(pk=self.project.pk).first() or self.project
        old = self.copied("OLD/9", old_sponsor_project=project)
        for number in ("77", "78", "77", ""):
            InvoiceLine.objects.create(invoice=old, material=self.bricks, slum=self.slum, phase="p1", source="copied", challan_number=number,
                                       rate=D("1"), gst_percent=D("0"))
        rows = {row["Bill no."]: row for row in self.bills(status="")}
        self.assertEqual((rows["OLD/9"]["Challan numbers"], rows["OLD/9"]["Sponsor project"]), ("77, 78", project.name))
        self.assertEqual((rows["SK/412"]["Challan numbers"], rows["SK/412"]["Sponsor project"]), ("123", "HDFC 2026"))

    def test_two_sponsor_projects_are_joined_and_a_sponsor_without_one_is_named(self):
        houses = list(InvoiceHouse.objects.filter(line__invoice=self.bill).order_by("household_number", "id"))
        InvoiceHouse.objects.filter(household_number=houses[-1].household_number).update(sponsor_project=None, sponsor=None, avni_sponsor_name="BAML")
        self.assertEqual(self.bills(status="")[0]["Sponsor project"], "BAML, HDFC 2026")


class OldBillGoneTests(CopyCase):
    def setUp(self):
        super().setUp()
        self.copy()
        old = OldInvoice.objects.get(invoice_number="K3")
        self.bill = Invoice.objects.get(old_id=old.pk)
        self.accounts = make_user("sunita-2", "Account")
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.old.city))[0])
        self.client.force_login(self.accounts)
        self.address = reverse("invoices:invoice", args=[self.bill.pk])

    def delete_old(self):
        InvoiceItems.objects.filter(invoice=self.bill.old_id).delete()
        OldInvoice.objects.filter(pk=self.bill.old_id).delete()

    def press(self, reason="Deleted in the old screen"):
        answer = self.client.post(reverse("invoices:bill_cancel", args=[self.bill.pk]), {"reason": reason}, follow=True)
        self.bill.refresh_from_db()
        return answer

    def test_while_the_old_bill_is_there_it_is_cancelled_there(self):
        self.assertNotContains(self.client.get(self.address), "can be cancelled here")
        self.assertContains(self.press(), "cancel it there")
        Invoice.objects.filter(pk=self.bill.pk).update(old_invoice=None)        # the link lost by mistake
        self.assertContains(self.press(), "cancel it there")
        self.assertEqual(self.bill.status, "entered")

    def test_a_copy_that_does_not_know_its_old_bill_is_not_gone(self):
        Invoice.objects.filter(pk=self.bill.pk).update(old_invoice=None, old_id=None)
        self.assertContains(self.press(), "cancel it there")
        self.assertEqual(self.bill.status, "entered")

    def test_gone_it_is_cancelled_here_with_a_reason(self):
        self.delete_old()
        page = self.client.get(self.address)
        self.assertContains(page, "The old bill was deleted in the old screen")
        self.assertContains(page, "can be cancelled here")
        self.assertNotContains(page, "change it in the old screen")
        self.assertIn("can be cancelled here", bills.payment_stop(Invoice.objects.get(pk=self.bill.pk)))
        self.assertContains(self.press("short"), "Write why")
        self.assertEqual(self.bill.status, "entered")
        rows = InvoiceHouse.objects.filter(line__invoice=self.bill)
        self.assertTrue(rows.filter(is_active=True).exists())
        self.press()
        self.assertEqual((self.bill.status, self.bill.cancelled_by, rows.filter(is_active=True).count()), ("cancelled", self.accounts, 0))
        self.assertEqual(InvoiceEvent.objects.filter(invoice=self.bill).last().comment, "Deleted in the old screen")
        self.assertNotContains(self.client.get(self.address), "can be cancelled here")

    def test_the_nightly_copy_leaves_it_cancelled_and_stops_listing_it(self):
        self.delete_old()
        self.assertEqual([row["number"] for row in self.copy().deleted_in_old], ["K3"])
        self.press()
        counted = Invoice.objects.count()
        report = self.copy()
        self.bill.refresh_from_db()
        self.assertEqual((report.deleted_in_old, report.failed, self.bill.status, Invoice.objects.count()), ([], [], "cancelled", counted))
        self.assertTrue(copying.touched(self.bill))

    def test_a_paid_one_only_by_an_administrator(self):
        self.delete_old()
        Invoice.objects.filter(pk=self.bill.pk).update(status="paid", paid_on=timezone.now())
        self.assertNotContains(self.client.get(self.address), 'name="reason"')
        self.assertContains(self.press(), "Only an administrator cancels a paid bill")
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(self.address), 'name="reason"')
        self.press()
        self.assertEqual(self.bill.status, "cancelled")

    def test_a_paid_one_is_taken_out_of_paid_first_to_free_its_houses(self):
        Invoice.objects.filter(pk=self.bill.pk).update(status="paid", paid_on=timezone.now())
        asked = {"action": "unpaid", "reason": "Paid by mistake, never billed"}
        address = reverse("invoices:marks_json", args=[self.bill.pk])
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(address, json.dumps(asked), content_type="application/json").status_code, 409)
        self.delete_old()
        self.assertEqual(self.client.post(address, json.dumps(asked), content_type="application/json").status_code, 200)
        self.press()
        self.assertEqual((self.bill.status, InvoiceHouse.objects.filter(line__invoice=self.bill, is_active=True).count()), ("cancelled", 0))

    def test_only_for_the_city_and_only_post(self):
        self.delete_old()
        self.assertEqual(self.client.get(reverse("invoices:bill_cancel", args=[self.bill.pk])).status_code, 405)
        other = make_user("other", "Account")
        other.groups.add(Group.objects.get_or_create(name="Elsewhere")[0])
        self.client.force_login(other)
        self.assertEqual(self.press().status_code, 403)
        self.assertEqual(self.bill.status, "entered")
