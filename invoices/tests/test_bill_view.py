from django.contrib.auth.models import Group
from django.urls import reverse

from invoices import bills
from invoices.models import BOTH, NEW_ONLY, BillEntrySwitch, CitySetting, Invoice
from invoices.tests.support import make_user
from invoices.tests.test_copying import CopyCase
from mastersheet.models import Invoice as OldInvoice


class CopiedBillViewTests(CopyCase):
    def setUp(self):
        super().setUp()
        BillEntrySwitch.objects.create(pk=1, mode=BOTH)
        self.copy()
        self.bill = Invoice.objects.get(old_id=OldInvoice.objects.get(invoice_number="K3").pk)
        self.accounts = make_user("sunita-2", "Account")
        self.accounts.groups.add(Group.objects.get_or_create(name=str(self.old.city))[0])
        self.client.force_login(self.accounts)

    def test_every_item_and_house_is_shown_read_only(self):
        page = self.client.get(reverse("invoices:invoice", args=[self.bill.pk]))
        self.assertTemplateUsed(page, "invoices/bill_view.html")
        for text in ("Bricks-230 Phase-1", "Cement-4 Bags Phase-1", "copied from the old screen", "Open in the old screen",
                     "cannot be changed on this page", "Copied from old screen"):
            self.assertContains(page, text)
        self.assertContains(page, "5, 6")
        self.assertNotContains(page, "Save changes")
        self.assertNotContains(page, 'id="inv-cancel"')
        self.assertNotContains(page, "Mark paid")

    def test_the_server_refuses_changes_while_the_old_screen_is_open(self):
        with self.assertRaises(bills.Refused):
            bills.save({"vendor": self.bill.vendor_id, "version": self.bill.version}, self.accounts, self.bill, finish=True)
        with self.assertRaises(bills.Refused):
            bills.mark_paid(self.bill, self.accounts)
        with self.assertRaises(bills.Refused):
            bills.cancel(self.bill, self.accounts, "Entered against the wrong vendor")

    def test_paid_here_once_the_city_is_new_only(self):
        CitySetting.objects.update_or_create(city=self.old.city, defaults={"stage": NEW_ONLY})
        page = self.client.get(reverse("invoices:invoice", args=[self.bill.pk]))
        self.assertContains(page, "Mark paid")
        self.assertContains(page, "can be looked up only")
        self.client.post(reverse("invoices:bill_paid", args=[self.bill.pk]))
        self.bill.refresh_from_db()
        self.assertEqual(self.bill.status, "paid")
        with self.assertRaises(bills.Refused):
            bills.save({"vendor": self.bill.vendor_id, "version": self.bill.version}, self.accounts, self.bill, finish=True)
