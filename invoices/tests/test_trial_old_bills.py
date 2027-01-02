from invoices import bills, compose, desk
from invoices.models import BOTH, TRIAL, BillEntrySwitch, Invoice, InvoiceHouse
from invoices.tests.support import DAY
from invoices.tests.test_dashboard import TODAY, DashboardCase


def set_switch(mode):
    BillEntrySwitch.objects.update_or_create(pk=1, defaults={"mode": mode})


class TrialOverOldBillsTests(DashboardCase):
    def setUp(self):
        super().setUp()
        self.old = self.enter(bill_number="OLD/1")
        Invoice.objects.filter(pk=self.old.pk).update(source="copied")
        set_switch(TRIAL)

    def houses(self, draft):
        return sorted({house["number"] for line in draft["lines"] for house in line["houses"]})

    def old_bill(self, there):
        """The old bill before it was entered (False) and after."""
        Invoice.objects.filter(pk=self.old.pk).update(status="entered" if there else "cancelled")
        InvoiceHouse.objects.filter(line__invoice=self.old).update(is_active=there)

    def ready(self, invoice=None):
        return [group["challan"]["number"] for group in compose.ready(self.city, self.vendor, TODAY, invoice=invoice) if group["state"] == "ready"]

    def test_a_trial_bill_cannot_take_what_an_old_screen_bill_has(self):
        draft = bills.build(self.form(bill_number="T/1"), self.accounts, today=TODAY)
        self.assertTrue(draft["practice"])
        self.assertEqual(self.houses(draft), [])
        self.assertIn("OLD/1", next(remark for remark in draft["remarks"] if remark.code == "A1").text)

    def test_the_challan_is_on_neither_the_bill_page_nor_the_desk(self):
        self.assertEqual(self.ready(), [])
        for mode in (TRIAL, BOTH):
            set_switch(mode)
            card = next(card for card in desk.build_cards(self.city, TODAY) if card["vendor"] == self.vendor)
            self.assertEqual(card["houses_ready"], 0)

    def test_a_trial_bill_hides_its_challan_from_the_next_one_until_it_is_deleted(self):
        self.old_bill(False)
        self.assertEqual(len(self.ready()), 1)
        trial = self.enter(bill_number="T/1")
        self.assertEqual(self.ready(), [])
        self.assertEqual(self.houses(bills.build(self.form(bill_number="T/2"), self.accounts, today=TODAY)), [])
        self.assertEqual(len(self.ready(trial)), 1)
        bills.delete_trial(trial, self.accounts)
        self.assertEqual(len(self.ready()), 1)

    def test_a_trial_bill_holds_nothing_for_a_real_one(self):
        self.old_bill(False)
        self.enter(bill_number="T/1")
        set_switch(BOTH)
        self.assertEqual(self.houses(bills.build(self.form(bill_number="R/1"), self.accounts, today=TODAY)), ["415", "416"])

    def test_a_saved_trial_bill_keeps_its_houses_when_the_old_bill_comes_later(self):
        self.old_bill(False)
        trial = self.enter(bill_number="T/1")
        self.old_bill(True)
        draft = bills.build(self.form(bill_number="T/1", version=trial.version), self.accounts, trial, today=TODAY)
        self.assertEqual(self.houses(draft), ["415", "416"])
        self.assertIn("OLD/1", next(remark for remark in draft["remarks"] if remark.code == "A27").text)

    def other_items_on_the_old_bill(self, **fields):
        """The old bill has one item only, as when it calls the others by another name."""
        keep = self.old.lines.order_by("id").first()
        InvoiceHouse.objects.filter(line__invoice=self.old).exclude(line=keep).delete()
        Invoice.objects.filter(pk=self.old.pk).update(**fields)

    def test_an_old_bill_holds_the_whole_phase_of_its_houses(self):
        self.other_items_on_the_old_bill()
        for mode in (TRIAL, BOTH):
            set_switch(mode)
            self.assertEqual(self.ready(), [])
            draft = bills.build(self.form(bill_number="T/1"), self.accounts, today=TODAY)
            self.assertEqual(self.houses(draft), [])
            self.assertTrue([remark for remark in draft["remarks"] if "material is already on bill OLD/1" in remark.text])

    def test_an_old_bill_from_before_the_challan_or_of_another_vendor_does_not(self):
        self.other_items_on_the_old_bill(bill_date=DAY(2026, 1, 1))
        self.assertEqual(len(self.ready()), 1)
        Invoice.objects.filter(pk=self.old.pk).update(bill_date=TODAY, vendor=self.navkar)
        self.assertEqual(len(self.ready()), 1)

    def test_real_bills_still_refuse_them(self):
        set_switch(BOTH)
        draft = bills.build(self.form(bill_number="R/1"), self.accounts, today=TODAY)
        self.assertFalse(draft["practice"])
        self.assertEqual(self.houses(draft), [])
        self.assertTrue([remark for remark in draft["remarks"] if remark.code == "A1"])

    def test_a_trial_bill_on_old_bill_houses_cannot_be_made_real(self):
        self.old_bill(False)
        trial = self.enter(bill_number="T/2")
        self.old_bill(True)
        self.assertTrue(trial.is_practice)
        set_switch(BOTH)
        with self.assertRaises(bills.Refused) as refused:
            bills.make_real(trial, self.accounts, today=TODAY)
        self.assertTrue(any("would be left out" in remark.text for remark in refused.exception.remarks))

    def test_bills_entered_on_the_new_page_still_hold_houses_for_trial(self):
        Invoice.objects.filter(pk=self.old.pk).update(source="page")
        draft = bills.build(self.form(bill_number="T/3"), self.accounts, today=TODAY)
        self.assertEqual(self.houses(draft), [])
