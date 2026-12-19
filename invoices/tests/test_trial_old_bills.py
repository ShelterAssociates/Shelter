from invoices import bills, desk
from invoices.models import BOTH, TRIAL, BillEntrySwitch, Invoice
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

    def test_a_trial_bill_takes_houses_only_old_screen_bills_hold(self):
        draft = bills.build(self.form(bill_number="T/1"), self.accounts, today=TODAY)
        self.assertTrue(draft["practice"])
        self.assertEqual(self.houses(draft), ["415", "416"])
        notes = [remark for remark in draft["remarks"] if remark.code == "A27"]
        self.assertTrue(notes)
        self.assertIn("OLD/1", notes[0].text)
        self.assertFalse([remark for remark in draft["remarks"] if remark.code == "A1"])

    def test_the_desk_shows_them_ready_while_on_trial(self):
        card = next(card for card in desk.build_cards(self.city, TODAY) if card["vendor"] == self.vendor)
        self.assertEqual((card["state"], card["houses_ready"]), ("ready", 2))
        set_switch(BOTH)
        card = next(card for card in desk.build_cards(self.city, TODAY) if card["vendor"] == self.vendor)
        self.assertEqual(card["houses_ready"], 0)

    def test_real_bills_still_refuse_them(self):
        set_switch(BOTH)
        draft = bills.build(self.form(bill_number="R/1"), self.accounts, today=TODAY)
        self.assertFalse(draft["practice"])
        self.assertEqual(self.houses(draft), [])
        self.assertTrue([remark for remark in draft["remarks"] if remark.code == "A1"])

    def test_a_trial_bill_on_old_bill_houses_cannot_be_made_real(self):
        trial = self.enter(bill_number="T/2")
        self.assertTrue(trial.is_practice)
        set_switch(BOTH)
        with self.assertRaises(bills.Refused) as refused:
            bills.make_real(trial, self.accounts, today=TODAY)
        self.assertTrue(any("would be left out" in remark.text for remark in refused.exception.remarks))

    def test_bills_entered_on_the_new_page_still_hold_houses_for_trial(self):
        Invoice.objects.filter(pk=self.old.pk).update(source="page")
        draft = bills.build(self.form(bill_number="T/3"), self.accounts, today=TODAY)
        self.assertEqual(self.houses(draft), [])
